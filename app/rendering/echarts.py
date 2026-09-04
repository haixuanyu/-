from app.rendering.schemas import ChartBlock


def build_echarts_option(
    block: ChartBlock,
) -> dict:

    return {
        "tooltip": {
            "trigger": "axis",
        },

        "legend": {
            "show": len(block.series) > 1,
        },

        "grid": {
            "left": 50,
            "right": 25,
            "top": 45,
            "bottom": 45,
            "containLabel": True,
        },

        "xAxis": {
            "type": "category",
            "boundaryGap": any(
                series.type == "bar"
                for series in block.series
            ),
            "data": block.x_labels,
        },

        "yAxis": {
            "type": "value",
            "name": block.y_axis_name or "",
            "scale": True,
        },

        "series": [
            {
                "name": series.name,
                "type": series.type,
                "data": series.data,
                "smooth": (
                    series.type == "line"
                ),
                "showSymbol": False,
            }
            for series in block.series
        ],
    }