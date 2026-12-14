import pytest

from sapphire_flow.cli.gauge_zero_points import _parser

BASE = ["--tenant", "chwrr", "--station", "447", "--operator", "op"]


class TestParser:
    def test_dry_run_is_the_default(self) -> None:
        args = _parser().parse_args([*BASE, "set", "--kind", "manual"])
        assert args.apply is False

    def test_apply_is_explicit(self) -> None:
        args = _parser().parse_args([*BASE, "--apply", "set", "--kind", "manual"])
        assert args.apply is True

    def test_the_values_are_parsed(self) -> None:
        args = _parser().parse_args(
            [
                *BASE,
                "set",
                "--kind",
                "automatic",
                "--zero-point-masl",
                "1200.5",
                "--status",
                "confirmed",
                "--feed-offset-m",
                "-0.05",
                "--note",
                "instruction",
            ]
        )
        assert (args.zero_point_masl, args.status, args.feed_offset_m) == (
            1200.5,
            "confirmed",
            -0.05,
        )

    @pytest.mark.parametrize(
        "extra", [["--kind", "other"], ["--kind", "manual", "--status", "sure"], []]
    )
    def test_an_unknown_choice_or_a_missing_kind_is_refused(
        self, extra: list[str]
    ) -> None:
        with pytest.raises(SystemExit):
            _parser().parse_args([*BASE, "set", *extra])
