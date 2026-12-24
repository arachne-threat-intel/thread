import os

from tests.thread_app_test import ThreadAppTest


class TestSeedData(ThreadAppTest):
    """A test suite for the category and keyword data saved to the database at launch."""

    DB_TEST_FILE = os.path.join("tests", "threadtestseeddata.db")

    async def test_keyword_seeding_yields_to_event_loop(self):
        """Function to test that saving keywords lets other tasks (e.g. web requests) run while it saves."""
        keywords = {"Seed Group": {"full_aliases": ["Seed Alias"], "campaigns": ["Seed Campaign"]}}
        buildfile = self.write_temp_json(keywords)
        added = await self.assert_yields_while_writing(
            self.data_svc.insert_keyword_json_data(buildfile=buildfile), "keywords"
        )
        self.assertEqual(added, {"Seed Group", "Seed Alias", "Seed Campaign"})
        saved = await self.db.get_column_as_list(table="keywords", column="name")
        self.assertTrue(added.issubset(saved), "Keywords were not all saved.")

    async def test_category_seeding_yields_to_event_loop(self):
        """Function to test that saving categories lets other tasks (e.g. web requests) run while it saves."""
        categories = {f"seed-{i}": {"name": f"Seed {i}", "sub_categories": []} for i in range(3)}
        buildfile = self.write_temp_json(categories)
        # insert_category_json_data() replaces web_svc.categories_dict: restore it after this test
        self.create_patch(target=self.web_svc, attribute="categories_dict", new=dict(self.web_svc.categories_dict))
        await self.assert_yields_while_writing(
            self.data_svc.insert_category_json_data(buildfile=buildfile), "categories"
        )
        saved = await self.db.get_column_as_list(table="categories", column="keyname")
        self.assertTrue(set(categories).issubset(saved), "Categories were not all saved.")
