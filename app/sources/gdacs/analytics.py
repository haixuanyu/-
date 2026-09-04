from collections import Counter

from app.sources.gdacs.schemas import (
    GdacsEventInput,
    GdacsStatistics,
)

"""
目前的确定性算法：
    ✓ 数据行数
    ✓ 独立事件数
    ✓ 当前事件数
    ✓ 国家数
    ✓ 最高预警
    ✓ 预警等级分布
    ✓ 灾害类型分布
    
现阶段没加入:
    标准差
    波动率模型
    异常检测
    Z-score
    移动平均
    趋势回归
    灾害综合风险评分
"""
ALERT_PRIORITY = {
    "GREEN": 1,
    "YELLOW": 2,
    "ORANGE": 3,
    "RED": 4,
}


def calculate_gdacs_statistics(
    events: list[GdacsEventInput],
) -> GdacsStatistics:

    # --------------------------------------------------------
    # 1. 按 event_id 做事件级统计
    # --------------------------------------------------------

    unique_events: dict[
        int | str,
        GdacsEventInput,
    ] = {}

    for index, event in enumerate(events):

        key: int | str

        if event.event_id is not None:
            key = event.event_id
        else:
            key = f"row-{index}"

        existing = unique_events.get(key)

        if existing is None:
            unique_events[key] = event
            continue

        old_priority = ALERT_PRIORITY.get(
            existing.alert_level or "",
            0,
        )

        new_priority = ALERT_PRIORITY.get(
            event.alert_level or "",
            0,
        )

        # 同一个 event_id 出现多行时，
        # 统计层保留预警等级更高的一条
        if new_priority > old_priority:
            unique_events[key] = event

    event_list = list(
        unique_events.values()
    )

    # --------------------------------------------------------
    # 2. 预警等级
    # --------------------------------------------------------

    alert_counts = Counter(
        event.alert_level
        for event in event_list
        if event.alert_level
    )

    # --------------------------------------------------------
    # 3. 灾害类型
    # --------------------------------------------------------

    type_counts = Counter(
        event.event_type
        for event in event_list
        if event.event_type
    )

    # --------------------------------------------------------
    # 4. 当前事件
    # --------------------------------------------------------

    current_events = sum(
        1
        for event in event_list
        if event.is_current
    )

    # --------------------------------------------------------
    # 5. 国家
    # --------------------------------------------------------

    countries = {
        event.affected_country
        or event.country
        for event in event_list
        if (
            event.affected_country
            or event.country
        )
    }

    # --------------------------------------------------------
    # 6. 最高预警等级
    # --------------------------------------------------------

    highest_alert_level = None

    if alert_counts:

        highest_alert_level = max(
            alert_counts,
            key=lambda level: (
                ALERT_PRIORITY.get(
                    level,
                    0,
                )
            ),
        )

    return GdacsStatistics(
        total_records=len(events),

        unique_events=len(event_list),

        current_events=current_events,

        affected_country_count=len(
            countries
        ),

        highest_alert_level=(
            highest_alert_level
        ),

        alert_level_counts=dict(
            alert_counts
        ),

        event_type_counts=dict(
            type_counts
        ),
    )