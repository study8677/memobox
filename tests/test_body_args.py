import pytest

from memobox.cli import build_parser


@pytest.mark.parametrize(
    "argv",
    [
        ["write", "--subject", "subject", "--summary", "summary", "--body", "inline", "--body-file", "body.md"],
        ["write", "--subject", "subject", "--summary", "summary", "--body-file", "body.md", "--body", "inline"],
    ],
)
def test_body_and_body_file_are_mutually_exclusive(argv):
    with pytest.raises(SystemExit):
        build_parser().parse_args(argv)


def test_body_alone_still_works():
    args = build_parser().parse_args(["write", "--subject", "subject", "--summary", "summary", "--body", "inline"])
    assert args.body == "inline"


def test_body_file_alone_still_works():
    args = build_parser().parse_args(["write", "--subject", "subject", "--summary", "summary", "--body-file", "body.md"])
    assert args.body_file == "body.md"
