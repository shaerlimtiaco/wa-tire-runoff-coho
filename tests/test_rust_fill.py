"""The Rust pit filler must give exactly the same answer as terrain.priority_flood_fill.

Skipped when the Rust program hasn't been built (cd rust/pitfill, then cargo build --release),
so the rest of the tests still run on machines without Rust, including GitHub Actions.
"""

import numpy as np
import pytest

import rust_fill
import terrain as tr

pytestmark = pytest.mark.skipif(not rust_fill.EXE.exists(), reason="Rust pitfill not built")


def test_rust_matches_python_exactly_on_bumpy_terrain_with_no_data():
    dem = rust_fill.made_up_terrain(80, seed=3)
    filled, seconds = rust_fill.fill_with_rust(dem)
    expected = tr.priority_flood_fill(dem)
    assert np.array_equal(np.isnan(filled), np.isnan(expected))
    assert np.array_equal(filled[~np.isnan(filled)], expected[~np.isnan(expected)])
    assert seconds >= 0


def test_rust_fills_a_pit_like_python():
    dem = np.full((5, 5), 10.0)
    dem[2, 2] = 1.0
    dem[0, 2] = 4.0
    filled, _ = rust_fill.fill_with_rust(dem)
    assert filled[2, 2] > 4.0
    np.testing.assert_array_equal(filled, tr.priority_flood_fill(dem))
