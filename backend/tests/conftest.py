import os
import tempfile

# Keep the module-level app (shogai.main.app) away from the real data folder and the public port.
os.environ["SHOGAI_DATA_DIR"] = tempfile.mkdtemp(prefix="shogai-test-")
os.environ["SHOGAI_PUBLIC_DIR"] = ""
os.environ["SHOGAI_PUBLIC_PORT"] = "0"
# ...and the local model's download (local-llm.sh files) away from the models this machine may have downloaded.
os.environ["SHOGAI_MODELS_DIR"] = tempfile.mkdtemp(prefix="shogai-test-models-")
# ...and the feedback service: tests that use it give an address of their own and a fake transport.
os.environ["SHOGAI_FEEDBACK_URL"] = "off"
# ...and GitHub: tests of the Mac app's updates likewise.
os.environ["SHOGAI_UPDATE_URL"] = "off"

import pi_heif  # noqa: E402
import pillow_heif  # noqa: E402
import pytest  # noqa: E402

from shogai.config import load_settings  # noqa: E402

# Tests write HEIC files with pillow-heif (a dev dependency: its x265 encoder is GPL) and read them with pi-heif, the
# decode-only library the app ships. Registering pi-heif second makes it the one that opens HEIC files.
pillow_heif.register_heif_opener()
pi_heif.register_heif_opener()
from shogai.store import Store  # noqa: E402


@pytest.fixture
def settings(tmp_path):
    return load_settings().with_overrides(
        data_dir=tmp_path / "data",
        gemini_api_key="test-key",
        frontend_dist=tmp_path / "no-dist",
        public_dir=None,  # -> data_dir/public
        public_port=0,
        relay_poll=0,  # tests sync by hand
        # Nothing listens here: a test never reaches a local model that happens to run on this machine.
        local_llm_url="http://127.0.0.1:9/v1",
    )


@pytest.fixture
def store(settings):
    return Store(settings.data_dir)
