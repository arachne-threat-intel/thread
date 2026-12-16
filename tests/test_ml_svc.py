import random
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import numpy as np
from sklearn.feature_extraction.text import CountVectorizer
from sklearn.linear_model import LogisticRegression

from threadcomponents.service.ml_svc import MAX_REJECTED_SHARE, NEGATIVES_PER_POSITIVE, MLService

TECH_ID = "T0001"
# Made-up vocabulary: words for the technique being tested, words for other techniques and everyday words
TECH_WORDS = ["payload", "obfuscates", "strings", "signature", "evades", "antivirus", "modified", "hash"]
OTHER_WORDS = ["registry", "keylogger", "screenshot", "scheduled", "task", "credentials", "browser", "exfiltrates"]
EVERYDAY_WORDS = [f"everyday{i}" for i in range(300)]


def make_texts(seed, words, count, length):
    """Returns a list of made-up texts using the given words."""
    rng = random.Random(seed)
    return [" ".join(rng.choices(words, k=length)) for _ in range(count)]


class TestMLService(IsolatedAsyncioTestCase):
    """A test suite for building the classification models."""

    async def asyncSetUp(self):
        # The made-up texts don't need their words filtered or shortened
        self.ml_svc = MLService(token_svc=AsyncMock(tokenize=AsyncMock(side_effect=lambda text: text)))
        self.positives = make_texts("positives", TECH_WORDS, 20, 8)
        self.other_examples = make_texts("others", OTHER_WORDS + EVERYDAY_WORDS, 1000, 8)
        # Rejected mappings are often long blocks of text, rather than single sentences
        self.rejected = make_texts("rejected", EVERYDAY_WORDS, 400, 120)
        self.neutral = make_texts("neutral", EVERYDAY_WORDS, 100, 8)

    def get_techniques(self, **kwargs):
        """Returns the techniques-dictionary with any reviewed samples (as kwargs) for the technique being tested."""
        return {
            "uid-1": {"id": TECH_ID, "name": "Technique", "example_uses": self.positives, **kwargs},
            "uid-2": {"id": "T0002", "name": "Other", "example_uses": self.other_examples},
        }

    async def flagged_share(self, model, texts):
        """Returns the share of texts which a model flags."""
        return np.mean(await self.ml_svc.analyze_document(*model, [{"text": text} for text in texts]))

    @staticmethod
    def get_flagging_everything_model():
        """Returns a model which flags any text it knows a word from."""
        cv = CountVectorizer().fit(OTHER_WORDS + EVERYDAY_WORDS)
        logreg = LogisticRegression().fit(np.eye(2, len(cv.vocabulary_)), [True, False])
        logreg.coef_[:] = 0
        logreg.intercept_[:] = 1
        return cv, logreg

    async def test_many_long_rejections_do_not_flood(self):
        """Tests that a technique with many long, rejected mappings does not start flagging unrelated text."""
        model = await self.ml_svc.build_models(TECH_ID, self.get_techniques(false_positives=self.rejected))

        self.assertIsNotNone(model, "A usable model was not built.")
        self.assertLess(await self.flagged_share(model, self.neutral), 0.05, "The model flags neutral text.")
        self.assertGreater(await self.flagged_share(model, self.positives), 0.8, "The model misses the technique.")

    async def test_rejections_are_limited(self):
        """Tests that rejected mappings never crowd out the examples from other techniques."""
        total = len(self.positives) * NEGATIVES_PER_POSITIVE
        for rejected_count in (0, 10, 100, 101, 200, 400):
            with self.subTest(rejected_count=rejected_count):
                rejected = self.rejected[:rejected_count]
                negatives, background = self.ml_svc.select_negatives(
                    TECH_ID, self.positives, rejected, self.other_examples
                )
                used = len(set(negatives) & set(rejected))
                self.assertEqual(used, min(rejected_count, int(total * MAX_REJECTED_SHARE)))
                self.assertEqual(len(negatives), total)
                self.assertFalse(set(negatives) & set(background), "The model is checked with its own training data.")

    async def test_sample_to_check_with_is_always_set_aside(self):
        """Tests that a technique with many positives still has text to check its model with."""
        positives = make_texts("many", TECH_WORDS, 500, 8)
        negatives, background = self.ml_svc.select_negatives(TECH_ID, positives, [], self.other_examples)
        self.assertEqual(len(background), 100)
        self.assertEqual(len(negatives), 900)

    async def test_shared_example_is_not_a_negative(self):
        """Tests that an example listed under two techniques is not used as a negative."""
        negatives, background = self.ml_svc.select_negatives(
            TECH_ID, self.positives, [], self.other_examples[:50] + self.positives[:5]
        )
        self.assertFalse(set(self.positives) & set(negatives + background))

    async def test_rejection_shared_with_another_technique_is_limited(self):
        """Tests that rejected mappings which are also another technique's examples do not get around the limit."""
        negatives, background = self.ml_svc.select_negatives(
            TECH_ID, self.positives, self.rejected, self.other_examples + self.rejected[:300]
        )
        self.assertEqual(len(set(negatives) & set(self.rejected)), 100)
        self.assertFalse(set(self.rejected) & set(background), "The model is checked with rejected mappings.")

    async def test_rebuild_is_repeatable(self):
        """Tests that the same data builds the same model, whatever order the reviewed samples are in."""
        reviewed = make_texts("reviewed", TECH_WORDS, 10, 8)
        models = []
        for step in (1, -1):
            techniques = self.get_techniques(true_positives=reviewed[::step], false_positives=self.rejected[::step])
            models.append(await self.ml_svc.build_models(TECH_ID, techniques))

        (cv_1, logreg_1), (cv_2, logreg_2) = models
        self.assertEqual(cv_1.vocabulary_, cv_2.vocabulary_)
        np.testing.assert_array_equal(logreg_1.coef_, logreg_2.coef_)
        np.testing.assert_array_equal(logreg_1.intercept_, logreg_2.intercept_)

    async def test_flooding_model_is_not_used(self):
        """Tests that a model flagging unrelated text is not returned, even though its score is good."""
        # Training with rejected mappings as the only negatives is what makes a model flag everything else
        negatives = (self.rejected[:200], self.other_examples[:100])
        with patch.object(self.ml_svc, "select_negatives", return_value=negatives):
            with patch("threadcomponents.service.ml_svc.MAX_BACKGROUND_FLAGGED", 1):
                flooding = await self.ml_svc.build_models(TECH_ID, self.get_techniques(), model_score_threshold=0.9)
            self.assertIsNotNone(flooding, "The score alone should not stop this model.")
            self.assertGreater(await self.flagged_share(flooding, self.other_examples[100:200]), 0.5)

            self.assertIsNone(await self.ml_svc.build_models(TECH_ID, self.get_techniques()))

    async def test_text_with_no_known_words_is_not_flagged(self):
        """Tests that text a model knows no words from is not flagged, even by a model which flags everything else."""
        model = self.get_flagging_everything_model()
        self.assertEqual(await self.flagged_share(model, ["", "* * *", "unknownword"]), 0)

    async def test_failed_rebuild_keeps_previous_model(self):
        """Tests that the model in use is kept when its rebuild is not used."""
        with (
            patch.object(self.ml_svc, "get_pre_saved_models", return_value={TECH_ID: "previous"}),
            patch.object(self.ml_svc, "build_models", AsyncMock(return_value=None)),
            patch("threadcomponents.service.ml_svc.anyio.open_file") as mock_open,
        ):
            failed = await self.ml_svc.update_pickle_file([TECH_ID], [(TECH_ID, "Technique")], self.get_techniques())
        self.assertEqual(failed, [TECH_ID])
        mock_open.assert_not_called()

    async def test_few_samples(self):
        """Tests that a model can still be built when there are very few samples."""
        positives, other_examples = self.positives, self.other_examples
        for positive_count, other_count in ((1, 5), (2, 2), (2, 3), (3, 2), (2, 4)):
            with self.subTest(positive_count=positive_count, other_count=other_count):
                self.positives = positives[:positive_count]
                self.other_examples = other_examples[:other_count]
                self.assertIsNotNone(await self.ml_svc.build_models(TECH_ID, self.get_techniques()))
