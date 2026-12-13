import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.slugify import slugify


def test_lowercases_and_hyphenates():
    assert slugify("Hello World") == "hello-world"


def test_strips_punctuation_and_collapses_separators():
    assert slugify("  Hello,   World!!  ") == "hello-world"


def test_empty_title_is_empty_slug():
    assert slugify("") == ""
