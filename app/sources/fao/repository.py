from datetime import date

from sqlmodel import Session, func, select

from app.sources.fao.models import FaoFoodPriceIndex


FAO_INDEX_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("food", "食品价格总指数", "food_index"),
    ("meat", "肉类价格指数", "meat_index"),
    ("dairy", "奶类价格指数", "dairy_index"),
    ("cereals", "谷物价格指数", "cereals_index"),
    ("oils", "植物油价格指数", "oils_index"),
    ("sugar", "糖价格指数", "sugar_index"),
)


def list_fao_food_price_indices(
    session: Session,
    *,
    limit: int = 13,
) -> list[FaoFoodPriceIndex]:
    """获取最近 N 个月的 FAO 食品价格指数数据。从旧到新   N=13计算环比和同比"""
    statement = (
        select(FaoFoodPriceIndex)
        .where(FaoFoodPriceIndex.period.is_not(None))
        .where(FaoFoodPriceIndex.food_index.is_not(None))
        .order_by(
            FaoFoodPriceIndex.period.desc(),
            FaoFoodPriceIndex.id.desc(),
        )
        .limit(limit)
    )
    rows = list(session.exec(statement).all())
    rows.reverse()
    return rows


def get_latest_fao_period(session: Session) -> date | None:
    """获取 FAO 数据库当前最新的数据月份。"""
    statement = select(func.max(FaoFoodPriceIndex.period)).where(
        FaoFoodPriceIndex.food_index.is_not(None)
    )
    return session.exec(statement).one()
