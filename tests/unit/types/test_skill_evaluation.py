from dataclasses import replace
from datetime import UTC, datetime

import pytest

from sapphire_flow.store.skill_period_codec import (
    evaluation_context_content,
    parse_evaluation_context,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.skill_evaluation import (
    EvaluationInputPurpose,
    EvaluationKnowledge,
    EvaluationReference,
    ReferenceSupport,
    SkillEvaluation,
)
from tests.unit.store.test_skill_period_codec import _context


def evaluation() -> SkillEvaluation:
    return SkillEvaluation(
        start=ensure_utc(datetime(2013, 1, 1, tzinfo=UTC)),
        end=ensure_utc(datetime(2020, 1, 1, tzinfo=UTC)),
        reference=EvaluationReference.ORDINARY,
        input_purpose=EvaluationInputPurpose.ORDINARY,
        knowledge=EvaluationKnowledge.RETROSPECTIVE_CLOSURE,
        support=ReferenceSupport.MANUAL_DAILY,
    )


class TestSkillEvaluation:
    def test_roundtrip_and_key_bind_bounds(self) -> None:
        item = evaluation()
        context = replace(_context(), evaluation=item)
        assert parse_evaluation_context(evaluation_context_content(context)) == context
        assert (
            replace(item, start=ensure_utc(datetime(2014, 1, 1, tzinfo=UTC))).key
            != item.key
        )

    def test_run_can_choose_its_archive_boundary(self) -> None:
        item = replace(evaluation(), end=ensure_utc(datetime(2021, 1, 1, tzinfo=UTC)))
        item.validate_archive_boundary(None)
        item.validate_archive_boundary(item.end)
        item.validate_archive_boundary(item.start)
        with pytest.raises(ValueError, match="one archive era"):
            item.validate_archive_boundary(ensure_utc(datetime(2018, 1, 1, tzinfo=UTC)))
        context = replace(_context(), evaluation=item)
        assert parse_evaluation_context(evaluation_context_content(context)) == context

    def test_descriptor_tampering_refused(self) -> None:
        content = evaluation_context_content(
            replace(_context(), evaluation=evaluation())
        )
        content["evaluation_key"] = "a" * 64
        with pytest.raises(ValueError, match="descriptor digest"):
            parse_evaluation_context(content)

    def test_full_physical_interval_must_fit(self) -> None:
        item = evaluation()
        assert item.contains(
            ensure_utc(datetime(2019, 12, 30, 18, 15, tzinfo=UTC)),
            ensure_utc(datetime(2019, 12, 31, 18, 15, tzinfo=UTC)),
        )
        assert not item.contains(
            ensure_utc(datetime(2019, 12, 31, 18, 15, tzinfo=UTC)),
            ensure_utc(datetime(2020, 1, 1, 18, 15, tzinfo=UTC)),
        )
