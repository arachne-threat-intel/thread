import json
import os
import pickle
import tempfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from tests.misc import delete_db_file
from tests.thread_app_test import ThreadAppTest
from threadcomponents.constants import UID as UID_KEY
from threadcomponents.service import attack_data_svc
from threadcomponents.service.attack_data_svc import AttackDataService

TIME = "2024-01-01T00:00:00.000Z"
TIDS = ["T9001", "T9002.002", "T9002.001", "T9003", "T9004"]
# T9001 was replaced by T9002.002, which was itself replaced by T9002.001; T9003 has no replacement; T9004 is current
OLDEST, OLD, CURRENT, NO_REPLACEMENT, OTHER = [f"attack-pattern--{uuid4()}" for _ in TIDS]
UIDS = dict(zip(TIDS, [OLDEST, OLD, CURRENT, NO_REPLACEMENT, OTHER]))


def technique(tid, **fields):
    """Returns a technique as it appears in MITRE's data."""
    return {
        "type": "attack-pattern",
        "spec_version": "2.1",
        "id": UIDS[tid],
        "created": TIME,
        "modified": TIME,
        "name": f"Name of {tid}",
        "description": f"About {tid}",
        "external_references": [
            {"source_name": "mitre-attack", "external_id": tid, "url": f"https://attack.mitre.org/techniques/{tid}"}
        ],
        **fields,
    }


def revoked_by(source, target):
    """Returns the relationship that MITRE uses to record a replacement."""
    return {
        "type": "relationship",
        "spec_version": "2.1",
        "id": f"relationship--{uuid4()}",
        "created": TIME,
        "modified": TIME,
        "relationship_type": "revoked-by",
        "source_ref": source,
        "target_ref": target,
    }


def attack_release(version="20.2"):
    """Returns MITRE's data after the techniques have been retired."""
    collection = {
        "type": "x-mitre-collection",
        "spec_version": "2.1",
        "id": f"x-mitre-collection--{uuid4()}",
        "created": TIME,
        "modified": TIME,
        "name": "Enterprise ATT&CK",
        "x_mitre_version": version,
    }
    return [
        collection,
        technique("T9001", revoked=True),
        technique("T9002.002", revoked=True),
        technique("T9002.001"),
        technique("T9003", x_mitre_deprecated=True),
        technique("T9004"),
        revoked_by(OLDEST, OLD),
        revoked_by(OLD, CURRENT),
    ]


def dictionary_entry(tid, example_uses):
    """Returns a technique as it appears in attack_dict.json."""
    return {
        "id": tid,
        "name": f"Name of {tid}",
        "description": f"About {tid}",
        "similar_words": [f"Name of {tid}"],
        "example_uses": example_uses,
    }


class TestRetiredAttacks(ThreadAppTest):
    """A test suite for checking that techniques MITRE has retired are not suggested."""

    DB_TEST_FILE = os.path.join("tests", "threadtestretiredattacks.db")

    async def setUpAsync(self):
        # Start each test with a new DB, as these tests change which techniques are current
        delete_db_file(self.DB_TEST_FILE)
        await super().setUpAsync()
        # The techniques as they were before MITRE retired some of them
        for tid, uid in UIDS.items():
            await self.db.insert("attack_uids", {"uid": uid, "tid": tid, "name": f"Name of {tid}"})
        original = self.attack_data_svc.__dict__.copy()
        self.addCleanup(self.attack_data_svc.__dict__.update, original)
        self.attack_data_svc.json_tech = {
            OLDEST: dictionary_entry("T9001", ["shared", "oldest"]),
            OLD: dictionary_entry("T9002.002", ["shared", "old"]),
            CURRENT: dictionary_entry("T9002.001", [f"current {i}" for i in range(6)] + ["shared"]),
            NO_REPLACEMENT: dictionary_entry("T9003", [f"none {i}" for i in range(9)]),
            OTHER: dictionary_entry("T9004", ["other"]),
        }

    async def update_attack_data(self, objects=None):
        """Runs the update with mocked MITRE data."""
        self.create_patch(
            target=attack_data_svc,
            attribute="fetch_attack_stix_data_json",
            return_value={"objects": objects or attack_release()},
        )
        await self.rest_svc.fetch_and_update_attack_data()

    async def save_suggestions(self, tids, key="ml_techniques_found"):
        """Saves a sentence with suggestions; returns the saved sentence and the TIDs saved for it."""
        report_id = str(uuid4())
        await self.db.insert(
            "reports", {"uid": report_id, "title": report_id, "url": "retired.test", "current_status": "needs_review"}
        )
        sentence = {"text": "A sentence", "html": "A sentence", key: tids}
        if key == "ml_techniques_found":
            sentence[key] = [(tid, f"Name of {tid}") for tid in tids]
            await self.rest_svc.report_manager.save_ml_techniques(report_id, sentence, 0)
        else:
            await self.rest_svc.report_manager.save_reg_techniques(report_id, sentence, 0)
        saved = await self.db.get("report_sentences", equal={"report_uid": report_id})
        hits = await self.db.get("report_sentence_hits", equal={"report_uid": report_id})
        self.assertEqual(len(saved), 1, "The sentence was not saved once.")
        return saved[0], [hit["attack_tid"] for hit in hits]

    async def test_find_replacements(self):
        """Function to test that replacements are followed to a current technique, and that a loop ends."""
        self.create_patch(
            target=attack_data_svc,
            attribute="fetch_attack_stix_data_json",
            return_value={"objects": attack_release()},
        )
        find_retired = AttackDataService.find_retired_attacks
        expected = {
            OLDEST: {"tid": "T9001", "replacement": CURRENT},
            OLD: {"tid": "T9002.002", "replacement": CURRENT},
            NO_REPLACEMENT: {"tid": "T9003", "replacement": None},
        }
        self.assertEqual(find_retired(AttackDataService.fetch_attack_stix_data()), expected)

        loop = [technique("T9001", revoked=True), technique("T9002.002", revoked=True)]
        loop += [revoked_by(OLDEST, OLD), revoked_by(OLD, OLDEST)]
        attack_data_svc.fetch_attack_stix_data_json.return_value = {"objects": loop}
        retired = find_retired(AttackDataService.fetch_attack_stix_data())
        self.assertEqual({r["replacement"] for r in retired.values()}, {None})

    async def test_retired_suggestions(self):
        """Function to test that a retired technique is suggested as its replacement, or not at all."""
        await self.update_attack_data()
        for key in ["ml_techniques_found", "reg_techniques_found"]:
            for tids, expected in [
                (["T9002.002"], ["T9002.001"]),
                (["T9001"], ["T9002.001"]),
                (["T9001", "T9002.001", "T9002.002"], ["T9002.001"]),
                (["T9003", "T9004"], ["T9004"]),
                (["T9003"], []),
            ]:
                with self.subTest(key=key, tids=tids):
                    sentence, saved_tids = await self.save_suggestions(tids, key=key)
                    self.assertEqual(saved_tids, expected)
                    # A sentence left without suggestions should not be highlighted as having some
                    self.assertEqual(bool(sentence["found_status"]), bool(expected))

    async def test_retired_suggestion_missing_from_db(self):
        """Function to test the replacement is found if the DB was created after the technique was retired."""
        for uid in [OLDEST, OLD, NO_REPLACEMENT]:
            await self.db.delete("attack_uids", {"uid": uid})
        await self.update_attack_data()
        self.assertEqual((await self.save_suggestions(["T9002.002", "T9003"]))[1], ["T9002.001"])

    async def test_analysis_with_old_models_file(self):
        """Function to test what models for retired techniques find is saved as the replacement until a rebuild."""
        await self.update_attack_data()
        report = {"uid": str(uuid4()), "title": "Old models", "url": "old.models.test", "current_status": "queue"}
        await self.db.insert("reports", report)
        self.rest_svc.get_queue_for_user().append(report["url"])
        sentence = {"text": "A sentence", "html": "A sentence", "tag": "p", "ml_techniques_found": []}
        sentence["reg_techniques_found"] = []
        # The replacement has no model of its own
        model_dict = {tid: (tid, None) for tid in ["T9002.002", "T9003"]}
        self.create_patch(
            target=self.web_svc,
            attribute="map_all_html",
            new=AsyncMock(return_value=([], MagicMock(text="A sentence"))),
        )
        self.create_patch(target=self.token_svc, attribute="tokenize_sentence", return_value=[sentence])
        self.create_patch(
            target=self.ml_svc, attribute="build_pickle_file", new=AsyncMock(return_value=(False, model_dict))
        )
        self.create_patch(target=self.ml_svc, attribute="analyze_document", new=AsyncMock(return_value=[True]))
        analyze_html = self.create_patch(target=self.ml_svc, attribute="analyze_html", wraps=self.ml_svc.analyze_html)
        await self.rest_svc.start_analysis(criteria=report)
        # There is no use for the model of a technique without a replacement
        self.assertEqual(analyze_html.call_args.args[0], [*self.attack_data_svc.list_of_techs, ("T9002.002",) * 2])
        hits = await self.db.get("report_sentence_hits", equal={"report_uid": report["uid"]})
        self.assertEqual([hit["attack_tid"] for hit in hits], ["T9002.001"])

    async def test_replacements_saved_once_and_kept_up_to_date(self):
        """Function to test repeated updates do not duplicate replacements, and that a changed one is replaced."""
        await self.update_attack_data()
        first = await self.db.get("similar_words", equal={"similar_word": "T9001"})
        await self.update_attack_data()
        self.assertEqual(await self.db.get("similar_words", equal={"similar_word": "T9001"}), first)
        self.assertEqual([word["attack_uid"] for word in first], [CURRENT])

        # A later release retires the replacement too
        objects = [o for o in attack_release("21.0") if o["id"] != CURRENT]
        objects += [technique("T9002.001", revoked=True), revoked_by(CURRENT, OTHER)]
        await self.update_attack_data(objects)
        words = await self.db.get("similar_words", equal={"similar_word": "T9001"})
        self.assertEqual([word["attack_uid"] for word in words], [OTHER])
        self.assertEqual((await self.save_suggestions(["T9001", "T9002.001"]))[1], ["T9004"])

    async def test_confirmed_mapping_unchanged(self):
        """Function to test that an update leaves an existing confirmed mapping to a retired technique alone."""
        sentence, saved_tids = await self.save_suggestions(["T9002.002"])
        self.assertEqual(saved_tids, ["T9002.002"])
        await self.db.update("report_sentence_hits", where={"attack_uid": OLD}, data={"confirmed": 1})
        before = await self.db.get("report_sentence_hits", equal={"sentence_id": sentence[UID_KEY]})
        await self.update_attack_data()
        after = await self.db.get("report_sentence_hits", equal={"sentence_id": sentence[UID_KEY]})
        self.assertEqual(before, after)

    async def test_dictionary_update(self):
        """Function to test that retired techniques leave the dictionary, and their examples move to the replacement."""
        await self.update_attack_data()
        json_tech = self.attack_data_svc.json_tech
        self.assertEqual(set(json_tech), {CURRENT, OTHER})
        self.assertEqual(
            json_tech[CURRENT]["example_uses"], [f"current {i}" for i in range(6)] + ["shared", "oldest", "old"]
        )
        self.assertEqual(json_tech[CURRENT]["replaces"], ["T9001", "T9002.002"])
        self.assertNotIn("replaces", json_tech[OTHER])
        # The replacement now has enough examples for a model
        self.assertEqual(self.attack_data_svc.list_of_techs, [("T9002.001", "Name of T9002.001")])

        build_models = self.create_patch(target=self.ml_svc, attribute="build_models", new=AsyncMock(return_value=None))
        await self.ml_svc.build_pickle_file(self.attack_data_svc.list_of_techs, json_tech, force=True)
        self.assertEqual([call.args[0] for call in build_models.call_args_list], ["T9002.001"])

    async def test_techniques_missing_from_data_are_kept(self):
        """Function to test only techniques MITRE marks as retired are affected, in case the data is incomplete."""
        await self.update_attack_data([technique("T9004")])
        self.assertEqual(set(self.attack_data_svc.json_tech), set(UIDS.values()))
        self.assertEqual((await self.save_suggestions(["T9002.001", "T9004"]))[1], ["T9002.001", "T9004"])

        # The same applies once some techniques have been retired: a missing replacement can still be suggested
        await self.update_attack_data()
        await self.update_attack_data([technique("T9004"), technique("T9001", revoked=True), revoked_by(OLDEST, OLD)])
        self.assertEqual(set(self.attack_data_svc.json_tech), {CURRENT, OTHER})
        self.assertEqual(self.attack_data_svc.json_tech[CURRENT]["replaces"], ["T9001", "T9002.002"])
        sentence, saved_tids = await self.save_suggestions(["T9002.002", "T9003", "T9004"])
        self.assertEqual(saved_tids, ["T9002.001", "T9004"])
        self.assertEqual(await self.data_svc.get_report_unique_techniques_count(sentence["report_uid"]), 2)

    async def test_data_without_techniques_is_refused(self):
        """Function to test that data with no current techniques changes nothing and is logged as an error."""
        await self.update_attack_data()

        async def current_state():
            tables = [await self.db.get(table) for table in ["attack_uids", "similar_words"]]
            service = self.attack_data_svc
            return tables, service.json_tech, service.retired_attacks, service.attack_version

        before = deepcopy(await current_state())
        software = {**technique("T9004"), "type": "tool", "id": f"tool--{uuid4()}"}
        collection = attack_release("99.0")[0]
        for objects in [[], [collection], [collection, software], [collection, technique("T9004", revoked=True)]]:
            with self.subTest(objects=objects):
                attack_data_svc.fetch_attack_stix_data_json.return_value = {"objects": objects}
                with self.assertLogs("threadcomponents.service.attack_data_svc", level="ERROR"):
                    await self.rest_svc.fetch_and_update_attack_data()
                self.assertEqual(await current_state(), before)

    async def test_failed_save_of_replacements_is_logged(self):
        """Function to test that a database failure when saving replacements is not silent."""
        self.create_patch(target=self.dao, attribute="run_sql_list", new=AsyncMock(return_value=False))
        with self.assertLogs("threadcomponents.service.data_svc", level="ERROR") as logs:
            await self.update_attack_data()
        self.assertIn("replace retired techniques", logs.output[0])

    async def test_rebuilt_model_replaces_retired_models(self):
        """Function to test a retired technique's model is removed when, and only when, its replacement is rebuilt."""
        await self.update_attack_data()
        old_models = {tid: f"old {tid}" for tid in ["T9001", "T9002.002", "T9003", "T9004"]}
        build_models = self.create_patch(target=self.ml_svc, attribute="build_models", new=AsyncMock())
        techs = (self.attack_data_svc.list_of_techs, self.attack_data_svc.json_tech)

        for rebuilding, built_model, expected in [
            # The new model did not score well enough: nothing is saved, so we keep the models we have
            (["T9002.001"], None, None),
            # Rebuilding a different technique
            (["T9004"], "new", {**old_models, "T9004": "new"}),
            (["T9002.001"], "new", {"T9002.001": "new", "T9003": "old T9003", "T9004": "old T9004"}),
        ]:
            with self.subTest(rebuilding=rebuilding, built_model=built_model), tempfile.TemporaryDirectory() as folder:
                models_file = Path(folder, "models.p")
                self.create_patch(target=self.ml_svc, attribute="dict_loc", new=str(models_file))
                self.create_patch(
                    target=self.ml_svc, attribute="get_pre_saved_models", return_value=(models := old_models.copy())
                )
                build_models.return_value = built_model
                await self.ml_svc.update_pickle_file(rebuilding, *techs, model_score_threshold=0.9)
                saved = pickle.loads(models_file.read_bytes()) if models_file.exists() else None
                self.assertEqual(saved, expected)
                self.assertEqual(models, expected or old_models)

    async def test_unique_techniques_count(self):
        """Function to test that retired techniques do not count towards the minimum for a report."""
        sentence, _ = await self.save_suggestions(["T9002.002", "T9003", "T9004"])
        report_id = sentence["report_uid"]
        self.assertEqual(await self.data_svc.get_report_unique_techniques_count(report_id), 3)
        await self.update_attack_data()
        self.assertEqual(await self.data_svc.get_report_unique_techniques_count(report_id), 1)

    async def test_nav_export_version(self):
        """Function to test that the Navigator layer states the ATT&CK version in use."""
        sentence, _ = await self.save_suggestions(["T9004"])
        title = sentence["report_uid"]

        async def exported_layer():
            _filename, layer = await self.web_api.report_exporter.nav_export(request)
            return json.loads(layer)

        request = AsyncMock()
        request.match_info = {self.web_svc.REPORT_PARAM: title}
        for version, number in [("20.2", 20.2), ("21.0", 21.0)]:
            await self.update_attack_data(attack_release(version))
            layer = await exported_layer()
            self.assertEqual(layer["version"], number)
            self.assertEqual(layer["description"], f"Enterprise techniques used by '{title}', ATT&CK v{version}")

        # A version that is not a number is still described
        self.attack_data_svc.attack_version = "22.0-beta"
        layer = await exported_layer()
        self.assertIsNone(layer["version"])
        self.assertIn("ATT&CK v22.0-beta", layer["description"])

        # If the version is not known, do not state one
        self.attack_data_svc.attack_version = None
        layer = await exported_layer()
        self.assertIsNone(layer["version"])
        self.assertEqual(layer["description"], f"Enterprise techniques used by '{title}'")

    def test_version_saved_with_dictionary(self):
        """Function to test that the version is known after a restart if the dictionary file is being updated."""
        with tempfile.TemporaryDirectory() as directory:
            settings = {"filepath": os.path.join(directory, "attacks.json"), "update": True}
            with open(settings["filepath"], "w") as attack_file:
                json.dump({}, attack_file)
            service = AttackDataService(attack_file_settings=settings)
            self.assertIsNone(service.attack_version)
            self.create_patch(
                target=attack_data_svc,
                attribute="fetch_attack_stix_data_json",
                return_value={"objects": attack_release()},
            )
            service.update_json_tech_with_flattened_attack_data(service.fetch_flattened_attack_data())
            restarted = AttackDataService(attack_file_settings=settings)
            self.assertEqual(restarted.attack_version, "20.2")
            self.assertEqual(set(restarted.json_tech), {CURRENT, OTHER})
