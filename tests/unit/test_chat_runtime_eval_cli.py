from scripts.run_chat_runtime_evaluation import build_parser, main


def test_cli_exposes_opt_in_review_packet_path():
    args = build_parser().parse_args([
        "--cases", "cases.json", "--output", "report.json",
        "--review-packet", "review.json",
    ])

    assert args.review_packet == "review.json"


def test_cli_refuses_to_overwrite_the_case_manifest(capsys):
    result = main(["--cases", "same.json", "--output", "same.json"])

    assert result == 2
    assert "must not overwrite" in capsys.readouterr().err


def test_cli_refuses_review_packet_aliasing_report_or_quality_sidecar(capsys):
    result = main([
        "--cases", "cases.json", "--output", "review.json", "--review-packet", "review.json",
    ])
    assert result == 2
    assert "separate local path" in capsys.readouterr().err

    result = main([
        "--cases", "cases.json", "--output", "report.json",
        "--review-packet", "research_quality_summary.json",
    ])
    assert result == 2
    assert "separate local path" in capsys.readouterr().err
