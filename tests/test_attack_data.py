import os
import threading
from unittest.mock import AsyncMock

from tests.thread_app_test import ThreadAppTest


class TestAttackData(ThreadAppTest):
    """A test suite for checking our handling of attack-data."""

    DB_TEST_FILE = os.path.join("tests", "threadtestattackdata.db")

    async def test_attack_list(self):
        """Function to test the attack list for the dropdown was created successfully."""
        # For our test attack data, we predict 2 will not be sub attacks (no Txx.xx TID) and 1 will be
        predicted = [
            {"uid": "d99999", "name": "Drain", "tid": "T1029", "inactive": 0, "parent_tid": None, "parent_name": None},
            {"uid": "f12345", "name": "Fire", "tid": "T1562", "inactive": 0, "parent_tid": None, "parent_name": None},
            {
                "uid": "f32451",
                "name": "Firaga",
                "tid": "T1562.004",
                "inactive": 0,
                "parent_tid": "T1562",
                "parent_name": "Fire",
            },
        ]
        # The generated dropdown list to check against our prediction
        result = self.web_api.attack_dropdown_list
        for attack_dict in predicted:
            self.assertTrue(attack_dict in result, msg=f"Attack {attack_dict} was expected but not present.")
        # Check that inactive attacks are in the database but not in the dropdown list
        inactive_attack_all = await self.db.get("attack_uids", equal={"inactive": 1})
        for inactive_attack in inactive_attack_all:
            self.assertFalse(inactive_attack in result, msg="Inactive attack was found in dropdown list.")

    async def test_update_attacks(self):
        """Function to test when new attacks are added to the database."""
        # Create a new attack to mock being added; confirm it is not already in the database
        new_attack = {"uid": "b12345", "tid": "T1489", "name": "Blizzard"}
        attacks = await self.db.get("attack_uids")
        if (new_attack in attacks) or (new_attack in self.web_api.attack_dropdown_list):
            self.skipTest("Could not test added attacks as database has specified attack already.")
        # Mock the retrieval of current Att%ck data to be this new attack and call the update method
        self.mock_current_attack_data(attack_list=[new_attack])
        await self.web_api.fetch_and_update_attack_data()
        # Re-obtain the attacks in the database and check the new attack is in the db and dropdown-list
        attacks = await self.db.get("attack_uids")
        # Tweak original attack-dict to be how they would be in the db and dropdown-list before assertions
        in_db = dict(new_attack, inactive=0)
        in_dropdown_list = dict(new_attack, inactive=0, parent_tid=None, parent_name=None)
        self.assertTrue(in_db in attacks, "New attack did not appear in database.")
        self.assertTrue(
            in_dropdown_list in self.web_api.attack_dropdown_list, "New attack did not appear in web-dropdown-list."
        )

    async def active_attack_data(self):
        """Helper-method to return the DB's active attacks as attack data, so an update with it flags none inactive."""
        current_attacks = await self.db.get("attack_uids")
        return {a["uid"]: {"name": a["name"], "tid": a["tid"]} for a in current_attacks if not a["inactive"]}

    async def test_update_attacks_yields_to_event_loop(self):
        """Function to test that saving attack data lets other tasks (e.g. web requests) run while it saves."""
        attack_data = await self.active_attack_data()
        new_attacks = {
            f"attack-pattern--yield-{i}": {
                "name": f"Yield {i}",
                "tid": f"T99{i:02d}",
                "similar_words": [f"Yield {i}"],
                "example_uses": [f"Example use {j} of Yield {i}." for j in range(3)],
            }
            for i in range(3)
        }
        attack_data.update(new_attacks)
        await self.assert_yields_while_writing(
            self.data_svc.update_db_with_flattened_attack_data(attack_data), "true_positives"
        )
        for attack_uid in new_attacks:
            saved = await self.db.get("true_positives", equal={"attack_uid": attack_uid})
            self.assertEqual(len(saved), 3, f"Example uses for {attack_uid} were not all saved.")

    async def test_new_attacks_saved_in_one_transaction_each(self):
        """Function to test that each new attack is saved with its related data in one transaction, not row by row."""
        attack_data = await self.active_attack_data()
        new_attacks = {
            f"attack-pattern--batch-{i}": {
                "name": f"Batch {i}",
                "tid": f"T96{i:02d}",
                "similar_words": [f"Batch {i}"],
                "example_uses": [f"Example use {j} of Batch {i}." for j in range(3)],
            }
            for i in range(2)
        }
        attack_data.update(new_attacks)
        run_sql_list = self.create_patch(target=self.dao, attribute="run_sql_list", wraps=self.dao.run_sql_list)
        execute_insert = self.create_patch(target=self.db, attribute="_execute_insert", wraps=self.db._execute_insert)
        await self.data_svc.update_db_with_flattened_attack_data(attack_data)
        self.assertEqual(run_sql_list.call_count, len(new_attacks), "New attacks were not saved one transaction each.")
        execute_insert.assert_not_called()
        for attack_uid in new_attacks:
            for table, column, expected in [
                ("attack_uids", "uid", 1),
                ("similar_words", "attack_uid", 1),
                ("true_positives", "attack_uid", 3),
            ]:
                saved = await self.db.get(table, equal={column: attack_uid})
                self.assertEqual(len(saved), expected, f"Rows in {table} for {attack_uid} were not all saved.")

    async def test_failed_attack_save_rolls_back_and_stops_update(self):
        """Function to test that a new attack which fails to save leaves none of its rows and stops the update."""
        attack_data = await self.active_attack_data()
        new_attacks = {
            f"attack-pattern--{name.lower()}": {
                "name": name,
                "tid": f"T970{i}",
                "similar_words": [name],
                "example_uses": example_uses,
            }
            for i, (name, example_uses) in enumerate(
                [("Saved", ["Accepted."]), ("Failed", ["Accepted.", "Rejected."]), ("Skipped", ["Accepted."])]
            )
        }
        attack_data.update(new_attacks)
        # Make the DB reject one example use: the failing attack's earlier rows are already written when it fails
        trigger = "reject_true_positive_test"
        create_trigger = (
            f"CREATE TRIGGER {trigger} BEFORE INSERT ON true_positives WHEN NEW.true_positive = 'Rejected.' "
            "BEGIN SELECT RAISE(ABORT, 'Rejected by test trigger'); END"
        )
        self.assertTrue(await self.db.run_sql_list(sql_list=[(create_trigger,)]), "Could not create the test trigger.")
        try:
            with (
                self.assertLogs("threadcomponents.database.thread_sqlite3", level="ERROR"),
                self.assertRaises(RuntimeError),
            ):
                await self.data_svc.update_db_with_flattened_attack_data(attack_data)
        finally:
            await self.db.run_sql_list(sql_list=[(f"DROP TRIGGER {trigger}",)])
        saved = await self.db.get("true_positives", equal={"attack_uid": "attack-pattern--saved"})
        self.assertEqual(len(saved), 1, "The attack saved before the failure was not kept.")
        for attack_uid in ["attack-pattern--failed", "attack-pattern--skipped"]:
            for table, column in [
                ("attack_uids", "uid"),
                ("similar_words", "attack_uid"),
                ("true_positives", "attack_uid"),
            ]:
                saved = await self.db.get(table, equal={column: attack_uid})
                self.assertFalse(saved, f"{attack_uid} has rows in {table} after the failed update.")

    async def test_offline_attack_import_yields_to_event_loop(self):
        """Function to test that importing attack data from a local JSON file lets other tasks run while it saves."""
        techniques = {f"attack-pattern--offline-{i}": f"T98{i:02d}" for i in range(3)}
        objects = []
        for attack_uid, tid in techniques.items():
            objects.append(
                {
                    "type": "attack-pattern",
                    "id": attack_uid,
                    "name": f"Offline {tid}",
                    "external_references": [{"source_name": "mitre-attack", "external_id": tid}],
                }
            )
            objects += [
                {"type": "relationship", "relationship_type": "uses", "target_ref": attack_uid, "description": f"{j}"}
                for j in range(2)
            ]
        buildfile = self.write_temp_json({"objects": objects})
        await self.assert_yields_while_writing(self.data_svc.insert_attack_json_data(buildfile), "true_positives")
        for attack_uid in techniques:
            saved = await self.db.get("true_positives", equal={"attack_uid": attack_uid})
            self.assertEqual(len(saved), 2, f"Example uses for {attack_uid} were not all saved.")

    async def test_attack_data_fetched_off_event_loop(self):
        """Function to test that the synchronous download and parse of attack data runs outside the event loop."""
        fetch_threads = []

        def fake_fetch():
            fetch_threads.append(threading.get_ident())
            return {}

        self.create_patch(target=self.attack_data_svc, attribute="fetch_flattened_attack_data", side_effect=fake_fetch)
        self.create_patch(target=self.data_svc, attribute="update_db_with_flattened_attack_data", new=AsyncMock())
        self.create_patch(target=self.attack_data_svc, attribute="update_json_tech_with_flattened_attack_data")
        await self.rest_svc.fetch_and_update_attack_data()
        self.assertEqual(len(fetch_threads), 1, "Attack data was not fetched.")
        self.assertNotEqual(fetch_threads[0], threading.get_ident(), "Attack data was fetched on the event loop.")
