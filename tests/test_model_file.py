import asyncio
import hashlib
import os
import pickle
import shutil
import subprocess
import sys
import tempfile
import threading
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import numpy as np

from threadcomponents.handlers.web_api import WebAPI
from threadcomponents.helpers import model_file
from threadcomponents.helpers.model_file import CHECKSUM_SUFFIX, UntrustedModelError, load_models, save_models
from threadcomponents.service.ml_svc import MLService

TRACKED_MODELS = os.path.join("threadcomponents", "models", "model_dict.p")
TECHNIQUES = {
    "uid-1": {"id": "T0001", "name": "One", "example_uses": [f"steals passwords {i}" for i in range(20)]},
    "uid-2": {"id": "T0002", "name": "Two", "example_uses": [f"takes screenshots {i}" for i in range(200)]},
}
TECH_LIST = [("T0001", "One"), ("T0002", "Two")]


class RunsCode:
    """Pickles to a call that creates a folder when it is loaded: a harmless stand-in for a harmful file."""

    def __init__(self, path):
        self.path = path

    def __reduce__(self):
        return os.mkdir, (self.path,)


class TestModelFile(IsolatedAsyncioTestCase):
    """A test suite for saving and loading the models file."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.path = os.path.join(self.folder, "model_dict.p")
        self.ml_svc = MLService(token_svc=AsyncMock(tokenize=AsyncMock(side_effect=lambda text: text)))
        self.ml_svc.dict_loc = self.path

    def write(self, data):
        with open(self.path, "wb") as file:
            file.write(data)

    def read(self, suffix=""):
        with open(self.path + suffix, "rb") as file:
            return file.read()

    def test_tracked_models_load(self):
        """Tests that the models file in this repository matches its checksum and has working models."""
        models = load_models(TRACKED_MODELS)
        self.assertGreater(len(models), 200)
        cv, logreg = next(iter(models.values()))
        self.assertEqual(logreg.predict(cv.transform(["uses a script"]).toarray()).shape, (1,))

    async def test_built_models_load(self):
        """Tests that models built by the installed libraries can be saved and loaded, with each recent pickle protocol."""
        rebuilt, built = await self.ml_svc.build_pickle_file(TECH_LIST, TECHNIQUES)
        self.assertTrue(rebuilt)
        for protocol in range(3, pickle.HIGHEST_PROTOCOL + 1):
            with self.subTest(protocol=protocol):
                self.write(pickle.dumps(built, protocol=protocol))
                model_file.record_checksum(self.path)
                rebuilt, loaded = await self.ml_svc.build_pickle_file(TECH_LIST, TECHNIQUES)
                self.assertFalse(rebuilt)
                self.assertEqual(loaded.keys(), built.keys())
                self.assertEqual(loaded["T0001"][0].vocabulary_, built["T0001"][0].vocabulary_)
                np.testing.assert_array_equal(loaded["T0001"][1].coef_, built["T0001"][1].coef_)

    async def test_changed_file_is_refused(self):
        """Tests that changing one byte of the models file stops it being loaded, and that it is not replaced."""
        save_models(self.path, {"T0001": 1})
        data = bytearray(self.read())
        data[-2] ^= 1
        self.write(bytes(data))

        with patch.object(model_file, "_ModelUnpickler") as unpickler, self.assertLogs(level="CRITICAL"):
            with self.assertRaises(UntrustedModelError):
                self.ml_svc.check_pre_saved_models()
            with self.assertRaises(UntrustedModelError):
                await self.ml_svc.build_pickle_file(TECH_LIST, TECHNIQUES)
            with self.assertRaises(UntrustedModelError):
                await self.ml_svc.update_pickle_file(["T0001"], TECH_LIST, TECHNIQUES)
            unpickler.assert_not_called()
        self.assertEqual(self.read(), bytes(data), "The refused file was replaced.")

    async def test_app_does_not_start_with_a_changed_file(self):
        """Tests that Thread checks the models file as it starts, and stops before anything else if it was changed."""
        save_models(self.path, {"T0001": 1})
        self.write(b"changed")
        web_api = AsyncMock(ml_svc=self.ml_svc)
        with self.assertLogs(level="CRITICAL"), self.assertRaises(UntrustedModelError):
            await WebAPI.pre_launch_init(web_api)
        web_api.token_svc.init.assert_not_called()

    def test_missing_or_empty_checksum_is_refused(self):
        """Tests that a models file without a recorded checksum is refused."""
        self.write(pickle.dumps({}))
        with self.assertLogs(level="CRITICAL"):
            with self.assertRaises(UntrustedModelError):
                load_models(self.path)
            with open(self.path + CHECKSUM_SUFFIX, "w"):
                pass
            with self.assertRaises(UntrustedModelError):
                load_models(self.path)

    def test_other_types_are_refused(self):
        """Tests that a file which would run code is refused, even when its checksum is recorded."""
        created = os.path.join(self.folder, "created")
        data = pickle.dumps({"T0001": RunsCode(created)})
        self.write(data)
        model_file.record_checksum(self.path)
        with self.assertRaisesRegex(UntrustedModelError, "not allowed: .*mkdir.* delete the models file"):
            load_models(self.path)
        self.assertFalse(os.path.exists(created), "Loading the file ran its code.")
        # Confirm the file would have run code if it was not for the check
        pickle.loads(data)
        self.assertTrue(os.path.exists(created))

    def test_load_during_a_save(self):
        """Tests that there is always a checksum listed for the file in place, at each step of a save."""
        save_models(self.path, {"T0001": 1})
        replace, loaded = os.replace, []

        def load_then_replace(source, destination):
            loaded.append(load_models(self.path))
            replace(source, destination)

        with patch.object(model_file.os, "replace", side_effect=load_then_replace):
            save_models(self.path, {"T0001": 2})
        loaded.append(load_models(self.path))
        self.assertEqual(loaded, [{"T0001": 1}, {"T0001": 1}, {"T0001": 2}])
        self.assertEqual(sorted(os.listdir(self.folder)), ["model_dict.p", "model_dict.p" + CHECKSUM_SUFFIX])

    def test_saves_at_the_same_time(self):
        """Tests that a second save waits for the first, so that the file in place always has its checksum listed."""
        replace, started, others = os.replace, threading.Event(), []

        def replace_during_another_save(source, destination):
            # Start a second save part-way through the first one, and give it time to finish if nothing stops it
            if not started.is_set():
                started.set()
                others.append(threading.Thread(target=save_models, args=(self.path, {"T0001": 2})))
                others[0].start()
                others[0].join(timeout=0.5)
            replace(source, destination)

        with patch.object(model_file.os, "replace", side_effect=replace_during_another_save):
            save_models(self.path, {"T0001": 1})
            others[0].join()
        self.assertEqual(load_models(self.path), {"T0001": 2})

    def test_save_does_not_trust_a_changed_file(self):
        """Tests that saving over a file with no checksum listed does not add that file's checksum."""
        save_models(self.path, {"T0001": 1})
        self.write(b"changed")
        save_models(self.path, {"T0001": 2})
        self.assertNotIn(hashlib.sha256(b"changed").hexdigest().encode(), self.read(CHECKSUM_SUFFIX))
        self.assertEqual(load_models(self.path), {"T0001": 2})

    async def test_no_models_file(self):
        """Tests that models are still built, and the app can still start, when there is no models file."""
        self.ml_svc.check_pre_saved_models()
        rebuilt, _models = await self.ml_svc.build_pickle_file(TECH_LIST, TECHNIQUES)
        self.assertTrue(rebuilt)
        self.ml_svc.check_pre_saved_models()
        await asyncio.to_thread(load_models, self.path)

    def test_record_checksum_command(self):
        """Tests the command for trusting a models file that was replaced by hand."""
        self.write(pickle.dumps({"T0001": 1}))
        command = [sys.executable, "-m", "threadcomponents.helpers.model_file"]
        result = subprocess.run([*command, self.path], capture_output=True, text=True, check=True)
        self.assertIn("Recorded SHA-256", result.stdout)
        self.assertEqual(load_models(self.path), {"T0001": 1})
        self.assertNotEqual(subprocess.run(command, check=False, capture_output=True).returncode, 0)
