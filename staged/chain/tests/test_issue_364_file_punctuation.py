"""Sentence punctuation must not hide files from issue budget estimates."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import budgets


def check_sentence_punctuation_counts_paths():
    separated = budgets.estimate("Files: src/a.py, src/b.py, tests/test_c.py")
    punctuated = budgets.estimate("See src/a.py. Also update src/b.py. Add tests/test_c.py.")
    assert punctuated == separated, (punctuated, separated)
    assert punctuated["size"] == "medium"
    assert punctuated["usd"] == 10.0 and punctuated["tokens"] == 500_000
    assert punctuated["basis"]["files"] == 3


def check_punctuation_preserves_distinct_file_count():
    estimate = budgets.estimate("See src/café.py! Repeat src/café.py? Also tests/test_c.py.")
    assert estimate["basis"]["files"] == 2
    assert budgets.estimate(None)["basis"]["files"] == 0


if __name__ == "__main__":
    check_sentence_punctuation_counts_paths()
    check_punctuation_preserves_distinct_file_count()
    print("issue 364 punctuation checks passed")
