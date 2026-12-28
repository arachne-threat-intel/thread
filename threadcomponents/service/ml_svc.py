# NOTICE: As required by the Apache License v2.0, this notice is to state this file has been modified by Arachne Digital
# This file has been moved into a different directory
# To see its full history, please use `git log --follow <filename>` to view previous commits and additional contributors

import asyncio
import logging
import os
import pickle
import random

import anyio
import numpy as np
from sklearn.feature_extraction.text import CountVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split

logger = logging.getLogger(__name__)

# How many negative examples to train with for every positive example
NEGATIVES_PER_POSITIVE = 10
# The largest share of the negatives which can be mappings that analysts rejected. The rest are example uses of other
# techniques. Without these, a model only sees rejected text as "negative" (often long blocks of text) and can learn to
# flag everything else.
MAX_REJECTED_SHARE = 0.5
# A new model is checked against up to this many example uses of other techniques, which it was not trained with...
BACKGROUND_SAMPLE_SIZE = 200
# ... and is not used if it flags more than this share of them
MAX_BACKGROUND_FLAGGED = 0.1
# A score is only compared with a threshold if it was measured with at least this many positive examples. With one,
# missing it is enough to fail, whatever the rest of the model is like
MIN_POSITIVES_TO_SCORE = 2


class MLService:
    # Service to perform the machine learning against the pickle file
    def __init__(self, token_svc, dir_prefix=""):
        self.token_svc = token_svc
        self.dir_prefix = dir_prefix
        # Specify the location of the models file
        self.dict_loc = os.path.join(self.dir_prefix, "threadcomponents", "models", "model_dict.p")

    async def build_models(self, tech_id, techniques, model_score_threshold=None):
        """
        Function to build Logistic Regression Classification models based off of the examples provided.
        The same examples always build the same model.

        The model_score_threshold is not applied to techniques with too few examples to score (about seven or fewer). As
        in a full build, only the check against unrelated text applies to those.

        :returns the model, or None if it flags too much unrelated text or does not meet the model_score_threshold
        """

        tech_name = None
        positives, rejected, other_examples = [], [], []
        for v in techniques.values():
            if v["id"] == tech_id:
                tech_name = v["name"]
                # Collect the example uses for positive training data
                positives += v["example_uses"]
                # Collect the true_positive and false_negative samples from reviewed reports for positive training data
                positives += v.get("true_positives", [])
                positives += v.get("false_negatives", [])
                # Collect the false_positive samples from reviewed reports for negative training data
                rejected += v.get("false_positives", [])
            else:
                other_examples += v["example_uses"]

        logger.info(f"Building Model | {tech_id=} {tech_name=}")

        await asyncio.sleep(0.001)  # Random sleep to avoid blocking the event loop

        # Rejected mappings are often long blocks of text. A model that only sees those as negatives can learn that long
        # text is negative and that anything else is the technique, so it needs a mix.
        negatives, background = self.select_negatives(tech_id, positives, rejected, other_examples)

        # Reviewed samples can arrive in any order; sort them so that the order does not change the model
        positives = sorted(positives)
        x = [await self.token_svc.tokenize(text) for text in positives + negatives]
        y = np.array([True] * len(positives) + [False] * len(negatives))

        await asyncio.sleep(0.001)  # Random sleep to avoid blocking the event loop

        # Build model based on that technique
        cv = CountVectorizer(max_features=2000)
        x = cv.fit_transform(np.array(x)).toarray()

        # Keep the same balance of positives and negatives in both parts of the split. This needs 2+ of each, and 6+ in
        # total so that the 20% to test with has room for both
        stratify = y if min(len(positives), len(negatives)) > 1 and len(y) > 5 else None
        x_train, x_test, y_train, y_test = train_test_split(x, y, test_size=0.2, random_state=0, stratify=stratify)
        logreg = LogisticRegression(max_iter=2500, solver="lbfgs")
        logreg.fit(x_train, y_train)

        model_score = logreg.score(x_test, y_test)
        logger.info(f"\tScore: {model_score}")

        await asyncio.sleep(0.001)  # Random sleep to avoid blocking the event loop

        can_score = y_test.sum() >= MIN_POSITIVES_TO_SCORE
        if isinstance(model_score_threshold, (int, float)) and can_score and (model_score < model_score_threshold):
            return None

        # The score alone can't spot a model which flags everything: its test data is drawn from its own training mix
        if background:
            flagged = np.mean(await self.analyze_document(cv, logreg, [{"text": text} for text in background]))
            logger.info(f"\tUnrelated text flagged: {flagged:.1%}")
            if flagged > MAX_BACKGROUND_FLAGGED:
                logger.warning(f"Model for {tech_id} not used: it flagged {flagged:.1%} of unrelated text")
                return None

        return (cv, logreg)

    @staticmethod
    def select_negatives(tech_id, positives, rejected, other_examples):
        """
        Function to pick the negative training data for a technique: rejected mappings (up to a limit) topped up with
        example uses of other techniques.

        :returns the negatives and a separate sample of other techniques' example uses, to check the model with
        """
        # A fixed seed per technique, so that a rebuild with the same data gives the same model
        rng = random.Random(tech_id)
        total = len(positives) * NEGATIVES_PER_POSITIVE

        # As above, sort so that the order the samples arrive in does not change which are picked
        max_rejected = int(total * MAX_REJECTED_SHARE)
        all_rejected = set(rejected)
        rejected = sorted(rejected)
        if len(rejected) > max_rejected:
            rejected = rng.sample(rejected, k=max_rejected)

        # An example use can be listed under many techniques: do not train with one as both a positive and a negative.
        # A sentence rejected for this technique can be another's example use: it must not get around the limit above
        other_examples = sorted(set(other_examples) - set(positives) - all_rejected)
        rng.shuffle(other_examples)
        # Set the checking sample aside first, so that a technique with many positives can't use it all for training
        background_size = min(BACKGROUND_SAMPLE_SIZE, len(other_examples) // 10)
        background, other_examples = other_examples[:background_size], other_examples[background_size:]
        return rejected + other_examples[: total - len(rejected)], background

    async def analyze_document(self, cv, logreg, sentences):
        cleaned_sentences = [await self.token_svc.tokenize(i["text"]) for i in sentences]

        Xnew = cv.transform(np.array(cleaned_sentences)).toarray()
        await asyncio.sleep(0.01)
        # A sentence with no words that the model knows gives it nothing to go on, so is never a match
        y_pred = logreg.predict(Xnew) & Xnew.any(axis=1)
        return np.array(y_pred.tolist())

    async def build_pickle_file(self, list_of_techs, techniques, force=False):
        """Returns the classification models for the data provided."""
        # Have the models been rebuilt on calling this method?
        rebuilt = False
        # If we are not forcing the models to be rebuilt, obtain the previously used models
        if not force:
            model_dict = self.get_pre_saved_models()
            # If the models were obtained successfully, return them
            if model_dict:
                return rebuilt, model_dict

        # Else proceed with building the models
        model_dict = {}
        total = len(list_of_techs)
        count = 1
        logger.info(
            "Building Classification Models.. This could take anywhere from ~30-60+ minutes. "
            "Please do not close terminal."
        )
        for tech_id, _ in list_of_techs:
            logger.info(f"[#] Building.... {count}/{total}")
            count += 1
            built_model = await self.build_models(tech_id, techniques)
            if built_model:
                model_dict[tech_id] = built_model
                rebuilt = True

        if rebuilt:
            logger.info("[#] Saving models to pickled file: " + os.path.basename(self.dict_loc))
            # Save the newly-built models
            model_bytes = pickle.dumps(model_dict)

            async with await anyio.open_file(self.dict_loc, "wb") as saved_dict:
                await saved_dict.write(model_bytes)

            logger.info("[#] Finished saving models.")

        return rebuilt, model_dict

    async def update_pickle_file(self, techs_to_rebuild, list_of_techs, techniques, model_score_threshold=None):
        """
        Updates the current classification models with the new attacks.
        If a technique has a 'replaces' list of retired techniques, their models are removed once it has a new model.

        :param techs_to_rebuild: List of new techniques to add to the models
        :param list_of_techs: List of ALL techniques including the new ones
        :param techniques: Dictionary of all techniques including the new ones
        :param model_score_threshold: The threshold score of accepting an update to the models
        :returns a list of the models which were not updated: they flagged too much unrelated text or did not meet the
            model_score_threshold
        """
        rebuilt, current_dict = await self.build_pickle_file(list_of_techs, techniques, force=False)
        if rebuilt:
            return  # models and pickle file include new attacks

        # If we retrieved the current models and they were not rebuilt, add/update the techs in the pickle file
        failed_to_update = []
        for tech in techs_to_rebuild:
            built_model = await self.build_models(tech, techniques, model_score_threshold=model_score_threshold)

            if built_model:
                current_dict[tech] = built_model
                # The new model takes over from any models of retired techniques that this technique replaces
                for technique in techniques.values():
                    if technique["id"] == tech:
                        for retired_tid in technique.get("replaces", []):
                            current_dict.pop(retired_tid, None)
            else:
                failed_to_update.append(tech)

        if len(techs_to_rebuild) > len(failed_to_update):
            model_bytes = pickle.dumps(current_dict)

            async with await anyio.open_file(self.dict_loc, "wb") as saved_dict:
                await saved_dict.write(model_bytes)

            logger.info("Finished updating models.")

        return failed_to_update

    def get_pre_saved_models(self, dictionary_location=None):
        """Function to retrieve previously-saved models via pickle."""
        if not dictionary_location:
            dictionary_location = self.dict_loc
        # Check the given location is a valid filepath
        if os.path.isfile(dictionary_location):
            logger.info("[#] Loading models from pickled file: " + os.path.basename(dictionary_location))

            # Open the model file
            with open(dictionary_location, "rb") as pre_saved_dict:
                # Attempt to load the model file's contents
                try:
                    # A UserWarning can appear stating the risks of using a different pickle version from sklearn
                    loaded = pickle.load(pre_saved_dict)
                    logger.info("[#] Successfully loaded models from pickled file")
                    return loaded
                # sklearn.linear_model.logistic has been required in a previous run; might be related to UserWarning
                except ModuleNotFoundError as mnfe:
                    logger.warning("Could not load existing models: " + str(mnfe))
                # An empty file has been passed to pickle.load()
                except EOFError as eofe:
                    logger.warning("Existing models file may be empty: " + str(eofe))

        # The provided location was not a valid filepath
        else:
            logger.warning("Invalid location given for existing models file.")
        # return None if pickle.load() was not successful or a valid filepath was not provided
        return None

    async def analyze_html(self, list_of_techs, model_dict, list_of_sentences):
        for tech_id, tech_name in list_of_techs:
            # If this loop takes long, the below logging-statement will help track progress
            # logger.info('%s/%s tech analysed' % (list_of_techs.index((tech_id, tech_name)), len(list_of_techs)))
            # If an older model_dict has been loaded, its keys may be out of sync with list_of_techs
            try:
                cv, logreg = model_dict[tech_id]
            except KeyError:  # Report to user if a model can't be retrieved
                logger.warning(
                    "Technique `"
                    + tech_id
                    + ", "
                    + tech_name
                    + "` has no model to analyse with. "
                    + "You can try deleting/moving models/model_dict.p to trigger re-build of models."
                )
                # Skip this technique and move onto the next one
                continue

            categories = await self.analyze_document(cv, logreg, list_of_sentences)
            for count, vals in enumerate(categories):
                await asyncio.sleep(0.001)
                if vals:
                    list_of_sentences[count]["ml_techniques_found"].append((tech_id, tech_name))

        return list_of_sentences
