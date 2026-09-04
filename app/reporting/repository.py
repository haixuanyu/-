from datetime import date, datetime, timezone

from sqlalchemy import func
from sqlmodel import Session, select

from app.reporting.models import (
    GeneratedReport,
)


def create_generated_report(
    session: Session,
    *,
    source: str,
    data_as_of: date,
    source_revision: str | None = None,
    report_response: dict,
    report_ir: dict,
) -> GeneratedReport:

    report = GeneratedReport(
        source=source,

        data_as_of=data_as_of,

        source_revision=source_revision,

        report_response=report_response,

        report_ir=report_ir,

        generated_at=datetime.now(
            timezone.utc
        ).replace(
            tzinfo=None
        ),
    )

    session.add(report)

    session.commit()

    session.refresh(report)

    return report

def get_latest_generated_report(
    session: Session,
    *,
    source: str,
) -> GeneratedReport | None:

    statement = (
        select(GeneratedReport)
        .where(
            GeneratedReport.source == source
        )
        .order_by(
            GeneratedReport.generated_at.desc(),
            GeneratedReport.id.desc(),
        )
        .limit(1)
    )

    return session.exec(
        statement
    ).first()


def count_generated_reports(
    session: Session,
    *,
    source: str,
) -> int:
    statement = (
        select(func.count())
        .select_from(GeneratedReport)
        .where(GeneratedReport.source == source)
    )

    return session.exec(statement).one()


def list_generated_reports(
    session: Session,
    *,
    source: str,
    offset: int = 0,
    limit: int = 10,
) -> list[GeneratedReport]:
    statement = (
        select(GeneratedReport)
        .where(GeneratedReport.source == source)
        .order_by(
            GeneratedReport.generated_at.desc(),
            GeneratedReport.id.desc(),
        )
        .offset(offset)
        .limit(limit)
    )

    return list(session.exec(statement).all())


def get_generated_report(
    session: Session,
    *,
    source: str,
    report_id: int,
) -> GeneratedReport | None:
    statement = select(GeneratedReport).where(
        GeneratedReport.source == source,
        GeneratedReport.id == report_id,
    )

    return session.exec(statement).first()
