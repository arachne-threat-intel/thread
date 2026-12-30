"""Tests for giving Thread a report's text, for pages it can't fetch."""

import json
import socket
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

from aiohttp import web

from tests.thread_app_test import ThreadAppTest
from threadcomponents.constants import UID as UID_KEY
from threadcomponents.enums import ReportStatus
from threadcomponents.helpers.pasted_text import MAX_PASTED_TEXT_LENGTH, PASTED_TEXT_NOTE, clean_pasted_text
from threadcomponents.service.ml_svc import MLService
from threadcomponents.service.rest_svc import RestService
from threadcomponents.service.web_svc import WebService

URL = "https://blog.example.invalid/pasted-report"
SCRIPT = '<script>alert("pasted")</script>'
IMAGE = '<img src="https://images.example.invalid/x.png" onerror="alert(1)">'
TEXT = f"The first made-up sentence talks about draining.\r\n{SCRIPT} is in the second.\n\n{IMAGE} ends it."


async def analyse_as_drain(_self, _list_of_techs, _model_dict, sentences):
    """Stands in for the ML models: every sentence has one technique."""
    for sentence in sentences:
        sentence["ml_techniques_found"] = [("T1029", "Drain")]
    return sentences


class TestPastedText(ThreadAppTest):
    async def setUpAsync(self):
        await super().setUpAsync()
        self.reset_queue()
        self.reset_queue(self.rest_svc_with_limit)
        await self.db.run_sql_list([("DELETE FROM reports",)])
        # The queue is checked by the tests themselves, when they want the analysis to run
        self.create_patch(target=RestService, attribute="check_queue", return_value=None)
        self.create_patch(target=MLService, attribute="build_pickle_file", return_value=(False, {}))
        self.create_patch(target=MLService, attribute="analyze_html", new=analyse_as_drain)
        # Any attempt to request or look up the source address fails the test
        self.fetch = self.create_patch(
            target=WebService, attribute="get_response_from_url", side_effect=AssertionError("Made a request")
        )
        self.lookup = self.create_patch(target=socket, attribute="getaddrinfo", wraps=socket.getaddrinfo)
        self.find_date = patch("threadcomponents.service.rest_svc.find_date").start()
        self.addCleanup(patch.stopall)

    def assert_nothing_requested(self):
        self.fetch.assert_not_called()
        self.find_date.assert_not_called()
        looked_up = [call.args[0] for call in self.lookup.call_args_list]
        self.assertFalse([host for host in looked_up if "example" in str(host)], "The source host was looked up")

    async def post(self, path="/rest", **data):
        response = await self.client.post(path, json=data)
        return response.status, (await response.json() if response.status != 204 else None)

    async def submit(self, text=TEXT, url=URL, title="Pasted report", path="/rest"):
        return await self.post(path, index="insert_report", title=title, url=url, report_text=text)

    async def add_failed_report(self, url=URL, title="Failed report", **extra):
        report = {"title": title, "url": url, "current_status": ReportStatus.QUEUE.value, "error": 1, **extra}
        report[UID_KEY] = await self.dao.insert_generate_uid("reports", report)
        return report

    async def add_text(self, title="Failed report", text=TEXT, path="/rest"):
        return await self.post(path, index="add_report_text", report_title=quote(title, safe=""), report_text=text)

    async def analyse_queued_report(self, rest_svc=None):
        rest_svc = rest_svc or self.rest_svc
        report = rest_svc.queue.get_nowait()
        await rest_svc.start_analysis(criteria=report)
        return report[UID_KEY]

    async def get_report(self, title):
        return (await self.db.get("reports", equal={"title": title}))[0]

    async def get_sentences(self, report_id):
        sentences = await self.db.get(
            "report_sentences", equal={"report_uid": report_id}, order_by_asc={"sen_index": 1}
        )
        return [sentence["text"] for sentence in sentences]

    async def test_submitted_text_is_analysed_without_requesting_the_url(self):
        status, _body = await self.submit()
        self.assertEqual(204, status)
        report_id = await self.analyse_queued_report()

        sentences = await self.get_sentences(report_id)
        self.assertEqual(3, len(sentences), sentences)
        self.assertEqual("The first made-up sentence talks about draining.", sentences[0])
        self.assertEqual(f"{SCRIPT} is in the second.", sentences[1])
        self.assertEqual(f"{IMAGE} ends it.", sentences[2])
        report = await self.get_report("Pasted report")
        self.assertEqual(ReportStatus.NEEDS_REVIEW.value, report["current_status"])
        self.assertFalse(report["error"])
        self.assertEqual(3, len(await self.db.get("report_sentence_hits", equal={"report_uid": report_id})))
        # No page elements, so no images which the browser would load
        self.assertEqual([], await self.db.get("original_html", equal={"report_uid": report_id}))
        self.assert_nothing_requested()

    async def test_pasted_html_is_shown_as_text_on_pages_and_exports(self):
        await self.submit()
        report_id = await self.analyse_queued_report()
        for hit in await self.db.get("report_sentence_hits", equal={"report_uid": report_id}):
            await self.db.update("report_sentence_hits", where={"uid": hit["uid"]}, data={"confirmed": 1})

        page = await (await self.client.get("/edit/Pasted%20report")).text()
        self.assertIn(PASTED_TEXT_NOTE.replace("'", "&#39;"), page)
        self.assertNotIn(SCRIPT, page)
        self.assertNotIn(IMAGE, page)
        self.assertIn("&lt;script&gt;alert(&#34;pasted&#34;)&lt;/script&gt;", page)
        self.assertIn("&lt;img src=", page)

        # Exports are JSON, which carries the text unchanged as a string
        exporter = self.web_api.report_exporter
        with patch.object(WebService, "REPORT_PARAM", "file"):
            request = type("Request", (), {"match_info": {"file": "Pasted report"}})()
            _name, navigator = await exporter.nav_export(request)
            pdf = await exporter.pdf_export(request)
            _name, attack_flow = await exporter.afb_export(request)
        comments = [technique["comment"] for technique in json.loads(navigator)["techniques"]]
        self.assertIn(f"{SCRIPT} is in the second.", comments)
        self.assertIn(f"{IMAGE} ends it.", comments)
        pdf_text = json.dumps(pdf)
        self.assertIn(PASTED_TEXT_NOTE, pdf_text)
        self.assertIn(json.dumps(f"{SCRIPT} is in the second.")[1:-1], pdf_text)
        self.assertNotIn("&lt;", navigator + pdf_text + attack_flow)

    async def test_home_page_marks_pasted_reports_and_offers_the_boxes(self):
        await self.submit(title="Pasted <b>report</b>")
        await self.add_failed_report(url="https://other.example.invalid/")
        page = await (await self.client.get("/")).text()
        self.assertIn('id="reportText"', page)
        self.assertIn("way round a login or a paywall", page)
        self.assertEqual(1, page.count("Pasted text</span>"))
        self.assertEqual(1, page.count("addReportText("))
        self.assertNotIn("<b>report</b>", page)

    async def test_failed_report_is_given_text_and_finishes_analysis(self):
        report = await self.add_failed_report()
        # What an analysis which failed part-way can leave behind
        await self.db.insert_with_backup(
            "report_sentences", {"report_uid": report[UID_KEY], "text": "Left over", "html": "", "sen_index": 0}
        )

        status, _body = await self.add_text()
        self.assertEqual(204, status)
        self.assertEqual(report[UID_KEY], await self.analyse_queued_report())

        self.assertEqual(1, len(await self.db.get("reports")))
        saved = await self.get_report("Failed report")
        self.assertEqual(ReportStatus.NEEDS_REVIEW.value, saved["current_status"])
        self.assertFalse(saved["error"])
        sentences = await self.get_sentences(report[UID_KEY])
        self.assertEqual(3, len(sentences), sentences)
        self.assertNotIn("Left over", sentences)
        backups = await self.db.get("report_sentences_initial", equal={"report_uid": report[UID_KEY]})
        self.assertEqual(3, len(backups))
        self.assertEqual([], self.rest_svc.get_queue_for_user())
        self.assert_nothing_requested()

    async def test_report_which_fails_with_pasted_text_can_be_given_new_text(self):
        await self.submit()
        report = self.rest_svc.queue.get_nowait()
        await self.rest_svc.error_report(report)

        status, _body = await self.add_text(title="Pasted report", text="A better made-up sentence.")
        self.assertEqual(204, status)
        report_id = await self.analyse_queued_report()
        self.assertEqual(["A better made-up sentence."], await self.get_sentences(report_id))
        self.assert_nothing_requested()

    async def test_text_is_only_added_once_and_only_to_failed_reports(self):
        await self.add_failed_report()
        self.assertEqual(204, (await self.add_text())[0])
        status, body = await self.add_text()
        self.assertEqual(500, status)
        self.assertIn("failed", body["error"])
        self.assertEqual(1, self.rest_svc.queue.qsize())
        self.assertEqual([URL], self.rest_svc.get_queue_for_user())

        self.assertEqual(500, (await self.add_text(title="No such report"))[0])
        status, body = await self.add_text(text="  \n ")
        self.assertIn("paste", body["error"])

    async def test_adding_text_respects_the_permission_checker(self):
        report = await self.add_failed_report(token="private-token")
        allowed = self.create_patch(target=WebService, attribute="action_allowed", side_effect=web.HTTPNotFound())
        status = (await self.client.post("/rest", json={"index": "add_report_text"})).status
        self.assertEqual(500, status)

        response = await self.client.post(
            "/rest", json={"index": "add_report_text", "report_title": "Failed%20report", "report_text": TEXT}
        )
        self.assertEqual(404, response.status)
        self.assertEqual("add-report-text", allowed.call_args.args[1])
        self.assertEqual(report["token"], allowed.call_args.kwargs["context"]["report"]["token"])
        self.assertEqual(0, self.rest_svc.queue.qsize())
        self.assertEqual([], await self.db.get("report_pasted_text"))

    async def test_pasted_submissions_are_checked_for_duplicates_without_requests(self):
        await self.submit()
        _status, body = await self.submit(url="HTTP://BLOG.example.invalid/pasted-report/#part", title="Again")
        self.assertIn("1 already in the queue/duplicate URL(s)", body["info"])

        # A fetched submission doesn't request the pasted report's address when comparing the two
        self.create_patch(target=WebService, attribute="verify_url", return_value=None)
        compare = self.create_patch(target=WebService, attribute="urls_match", side_effect=AssertionError("Fetched"))
        status, _body = await self.post(index="insert_report", title="Other", url="https://other.example.invalid/")
        self.assertEqual(204, status)
        compare.assert_not_called()

        await self.add_failed_report()
        _status, body = await self.add_text()
        self.assertIn("already in the queue", body["error"])

    async def test_queue_limit_applies_to_pasted_text(self):
        queue = self.rest_svc_with_limit.get_queue_for_user()
        queue.extend(f"https://{n}.example.invalid/" for n in range(self.rest_svc_with_limit.QUEUE_LIMIT))
        _status, body = await self.submit(path="/limit/rest")
        self.assertIn("1 exceeded queue limit", body["info"])
        await self.add_failed_report()
        _status, body = await self.add_text(path="/limit/rest")
        self.assertIn("queue is full", body["error"])
        self.assertEqual(0, self.rest_svc_with_limit.queue.qsize())

    async def test_address_checks_apply_to_pasted_text(self):
        for url in ["http://192.0.2.1/report", "http://user:secret@example.invalid/", "http://example.invalid:99999/"]:
            status, body = await self.submit(url=url)
            self.assertEqual(500, status, url)
            self.assertIn("URL checks failed", body["error"])
        status, body = await self.post(index="insert_report", title="", url=URL, report_text=TEXT)
        self.assertIn("Missing value for title", body["error"])
        self.assertEqual([], await self.db.get("reports"))

    async def test_text_over_the_limit_is_refused_with_a_message(self):
        too_long = "a" * (MAX_PASTED_TEXT_LENGTH + 1)
        status, body = await self.submit(text=too_long)
        self.assertEqual(500, status)
        self.assertIn("100,001 characters and the limit is 100,000", body["error"])
        self.assertEqual(1, body["alert_user"])
        await self.add_failed_report()
        status, body = await self.add_text(text=too_long)
        self.assertIn("too long", body["error"])
        self.assertEqual(0, self.rest_svc.queue.qsize())
        # Exactly the limit is accepted
        self.assertEqual(204, (await self.submit(text="a" * MAX_PASTED_TEXT_LENGTH, url=URL + "-2"))[0])

    async def test_empty_box_fetches_the_page_as_before(self):
        verify = self.create_patch(target=WebService, attribute="verify_url", return_value=None)
        mapping = self.create_patch(target=WebService, attribute="map_all_html", return_value=(None, None))
        for number, text in enumerate(["", " \n\t ", None]):
            status, _body = await self.submit(text=text, url=f"https://{number}.example.invalid/", title=str(number))
            self.assertEqual(204, status)
            await self.analyse_queued_report()
        self.assertEqual(3, verify.call_count)
        self.assertEqual(3, mapping.call_count)
        self.assertEqual([], await self.db.get("report_pasted_text"))

    async def test_hosted_site_needs_a_check_which_makes_no_request(self):
        self.create_patch(target=self.web_svc, attribute="is_local", new=False)
        status, body = await self.submit()
        self.assertEqual(500, status)
        self.assertIn("not available", body["error"])
        self.assertNotIn('id="reportText"', await (await self.client.get("/")).text())

        self.client.app.permission_checker = AsyncMock(return_value=True)
        checker = AsyncMock(side_effect=ValueError("This address is blocked."))
        self.client.app.pasted_url_checker = checker
        status, body = await self.submit()
        self.assertIn("This address is blocked.", body["error"])
        self.assertEqual(URL, checker.call_args.args[1])
        await self.add_failed_report()
        status, body = await self.add_text()
        self.assertIn("This address is blocked.", body["error"])
        self.assertEqual(0, self.rest_svc.queue.qsize())

        checker.side_effect = None
        self.assertEqual(204, (await self.add_text())[0])
        self.assert_nothing_requested()

    async def test_pasted_text_survives_a_restart_and_is_deleted_with_its_report(self):
        await self.submit()
        self.reset_queue()
        await self.rest_svc.prepare_queue()
        report_id = await self.analyse_queued_report()
        self.assertEqual(3, len(await self.get_sentences(report_id)))
        self.assert_nothing_requested()

        await self.dao.delete("reports", {"uid": report_id})
        self.assertEqual([], await self.db.get("report_pasted_text"))

    async def test_missing_table_is_added_to_an_existing_database(self):
        await self.db.run_sql_list([("DROP TABLE report_pasted_text",)])
        await self.data_svc.ensure_pasted_text_table()
        await self.data_svc.ensure_pasted_text_table()
        self.assertEqual([], await self.db.get("report_pasted_text"))

    async def test_start_up_stops_if_the_table_cannot_be_added(self):
        await self.db.run_sql_list([("DROP TABLE report_pasted_text",)])
        refused = patch.object(self.db, "run_sql_list", AsyncMock(return_value=False))
        with refused, self.assertRaisesRegex(RuntimeError, "build-db"):
            await self.data_svc.ensure_pasted_text_table()

    async def test_start_up_does_not_create_a_table_which_is_already_there(self):
        with patch.object(self.db, "run_sql_list", AsyncMock(return_value=False)) as create:
            await self.data_svc.ensure_pasted_text_table()
        create.assert_not_called()

    async def test_start_up_stops_if_the_table_cannot_be_read(self):
        # On PostgreSQL, creating a table which exists succeeds even if this user has no access to it
        created = patch.object(self.db, "run_sql_list", AsyncMock(return_value=True))
        no_access = patch.object(self.db, "raw_select", AsyncMock(return_value=None))
        with created, no_access, self.assertRaisesRegex(RuntimeError, "grant"):
            await self.data_svc.ensure_pasted_text_table()

    def test_cleaning_keeps_text_and_removes_what_cannot_be_stored(self):
        self.assertEqual("a\nb\n\tc <b>", clean_pasted_text("  a\x00\r\nb\u2028\tc\x07 <b>\ud800 \n"))
