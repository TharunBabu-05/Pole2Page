import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fakes import make_context  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(params=["memory", "dynamo"])
def ctx(request):
    """The same scenario is run against both stores. They must behave identically."""
    return make_context(request.param)
