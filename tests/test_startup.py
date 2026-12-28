import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import AsyncMock, MagicMock, patch

import main
from threadcomponents.database.dao import Dao
from threadcomponents.database.thread_sqlite3 import ThreadSQLite
from threadcomponents.handlers.web_api import WebAPI
from threadcomponents.reports.report_exporter import ReportExporter
from threadcomponents.service.attack_data_svc import AttackDataService
from threadcomponents.service.data_svc import DataService
from threadcomponents.service.ml_svc import MLService
from threadcomponents.service.reg_svc import RegService
from threadcomponents.service.rest_svc import RestService
from threadcomponents.service.token_svc import TokenService
from threadcomponents.service.web_svc import WebService


class TestStartup(unittest.TestCase):
    """A test suite for launching Thread with main.start() on a SQLite database."""

    def setUp(self):
        """Wire up the services main() would create, using a database file that does not exist yet."""
        db_dir = tempfile.TemporaryDirectory()
        self.addCleanup(db_dir.cleanup)
        self.db_file = os.path.join(db_dir.name, "thread.db")

        dao = Dao(engine=ThreadSQLite(self.db_file))
        web_svc = WebService()
        self.data_svc = DataService(dao=dao, web_svc=web_svc)
        token_svc = TokenService()
        ml_svc = MLService(token_svc=token_svc)
        attack_data_svc = AttackDataService(attack_file_settings={"update": False})
        reg_svc = RegService()
        rest_svc = RestService(
            web_svc=web_svc,
            reg_svc=reg_svc,
            data_svc=self.data_svc,
            token_svc=token_svc,
            ml_svc=ml_svc,
            dao=dao,
            attack_data_svc=attack_data_svc,
        )
        services = {
            "dao": dao,
            "data_svc": self.data_svc,
            "token_svc": token_svc,
            "ml_svc": ml_svc,
            "reg_svc": reg_svc,
            "web_svc": web_svc,
            "rest_svc": rest_svc,
            "attack_data_svc": attack_data_svc,
        }
        website_handler = WebAPI(services=services, report_exporter=ReportExporter(services=services))

        self.background_task_kwargs = None

        async def stop_after_launch(**kwargs):
            """Stand in for the background tasks: record how they were called, then end start()'s loop."""
            self.background_task_kwargs = kwargs
            asyncio.get_running_loop().stop()

        tcp_site = MagicMock()
        tcp_site.return_value.start = AsyncMock()
        patchers = [
            # main() normally sets these module-level services
            patch.multiple(
                main,
                data_svc=self.data_svc,
                rest_svc=rest_svc,
                web_svc=web_svc,
                website_handler=website_handler,
                create=True,
            ),
            patch.object(main, "background_tasks", stop_after_launch),
            # Stay offline and don't open a port: skip the nltk pack check and the TCP listener
            patch.object(token_svc, "init", AsyncMock()),
            patch.object(main.web, "TCPSite", tcp_site),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        # start() sets its own event loop (closed when start() returns); don't leave it set for other tests
        self.addCleanup(asyncio.set_event_loop, None)

    def get_table_names(self):
        """Return the names of the tables in the test database."""
        with closing(sqlite3.connect(self.db_file)) as conn:
            return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

    def test_first_launch_builds_schema(self):
        """Test that a first launch on an empty database builds the schema before the app reads from it."""
        main.start("127.0.0.1", 9999, taxii_local=main.OFFLINE_BUILD_SOURCE, build=True)

        self.assertIn("reports", self.get_table_names())
        # The rest of the build (attack data, regions, categories, keywords) still runs in the background
        self.assertEqual(
            self.background_task_kwargs,
            {"taxii_local": main.OFFLINE_BUILD_SOURCE, "build": True, "json_file": None},
        )

    def test_launch_keeps_existing_data(self):
        """Test that a launch with build on keeps the data already in the database."""
        asyncio.run(self.data_svc.reload_database())
        with closing(sqlite3.connect(self.db_file)) as conn, conn:
            conn.execute("INSERT INTO keywords (uid, name) VALUES ('k1', 'APT1')")

        main.start("127.0.0.1", 9999, taxii_local=main.OFFLINE_BUILD_SOURCE, build=True)

        with closing(sqlite3.connect(self.db_file)) as conn:
            self.assertEqual(conn.execute("SELECT uid, name FROM keywords").fetchall(), [("k1", "APT1")])
