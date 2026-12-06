"""Stage 0 smoke test: the package is importable from the uv environment."""

import people_analytics


def test_package_importable():
    assert people_analytics.__version__ == "0.1.0"
