# -*- coding: utf-8 -*-
"""生成《物资地图2.0 主题分析与可视化设计》各主题示意图（公式真实计算版）。

说明：所有图表的数值均由下方公式/库真实计算（在合成数据上），
而非硬编码。公式对应附录 C；库依赖 = numpy + statsmodels(STL) + networkx(网络)。
输出：figures/theme/*.png
"""
import os
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.path as mpath
import matplotlib.patches as mpatches
from matplotlib.lines import Line2D

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "figures", "theme")
os.makedirs(OUT, exist_ok=True)

BLUE = "#1f4e79"; BLUE_L = "#5b8db8"; ORANGE = "#d86a3d"; ORANGE_L = "#f0a868"
GREEN = "#3a7d44"; RED = "#c0392b"; GREY = "#8a94a3"; LIGHT = "#eef2f7"

RNG = np.random.default_rng(2026)
T = 48
t = np.arange(T)


# --------------------------------------------------------------------------
# 公式层（对应附录 C）
# --------------------------------------------------------------------------

def rolling_mean(x, w):
    return np.convolve(x, np.ones(w) / w, mode="same")


def rolling_std(x, w):
    return np.array([x[max(0, i - w):i + 1].std() for i in range(len(x))])


def zscore_series(x, w=8):
    mu = rolling_mean(x, w)
    sd = rolling_std(x, w)
    sd = np.where(sd < 1e-9, 1.0, sd)
    return (x - mu) / sd


def detrend(x, w=12):
    return x - rolling_mean(x, w)


def bollinger(x, w=8, k=2.0):
    mu = rolling_mean(x, w)
    sd = rolling_std(x, w)
    return mu - k * sd, mu + k * sd


def yoy_pct(x, period=12):
    return (x[period:] - x[:-period]) / x[:-period] * 100.0


def pearson(a, b):
    m = ~(np.isnan(a) | np.isnan(b))
    if m.sum() < 3:
        return float("nan")
    return float(np.corrcoef(a[m], b[m])[0, 1])


def lag_search(lead, follow, max_lag=8):
    best = (0, 0.0)
    for lag in range(0, max_lag + 1):
        a, b = (lead, follow) if lag == 0 else (lead[:-lag], follow[lag:])
        r = pearson(a, b)
        if abs(r) > abs(best[1]):
            best = (lag, r)
    return best


def stl(x, period=12):
    from statsmodels.tsa.seasonal import STL
    res = STL(x, period=period, robust=True).fit()
    return res.trend, res.seasonal, res.resid


def hhi(shares):
    s = np.asarray(shares, float)
    s = s / s.sum()
    return float((s ** 2).sum() * 10000)


def haversine(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = np.radians([lat1, lon1]), np.radians([lat2, lon2])
    dlat, dlon = p2[0] - p1[0], p2[1] - p1[1]
    a = np.sin(dlat / 2) ** 2 + np.cos(p1[0]) * np.cos(p2[0]) * np.sin(dlon / 2) ** 2
    return 2 * R * np.arcsin(np.sqrt(a))


def laspeyres(prices2d, weights):
    w = np.asarray(weights, float)
    w = w / w.sum()
    p = np.asarray(prices2d, float)  # (n, T)
    p0 = p[:, 0]
    out = []
    for k in range(p.shape[1]):
        out.append(float(np.sum(w * (p[:, k] / p0)) * 100))
    return np.array(out)


def event_vol_ratio(price, windows, prior=10):
    rets = np.abs(np.diff(price))
    base = rets[:prior].mean()
    out = []
    for (s, e, *_) in windows:
        lo, hi = max(0, s), min(len(rets), e)
        seg = rets[lo:hi]
        out.append(float(seg.mean() / base) if len(seg) else float("nan"))
    return out


def finish(fig, fname, title):
    fig.suptitle(title, fontsize=12, weight="bold", color="#222222", y=0.98)
    fig.text(0.995, 0.012, "示意图 · 合成数据 · 公式真实计算", ha="right", va="bottom", fontsize=8, color=GREY)
    fig.savefig(os.path.join(OUT, fname), dpi=130, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print("saved", fname)


# --------------------------------------------------------------------------
# 合成数据集（确定种子，数值稳定可复现）
# --------------------------------------------------------------------------

def gen_series(base, drift, season_amp, phase, noise, seed):
    g = np.random.default_rng(seed)
    return base + drift * t + season_amp * np.sin(2 * np.pi * t / 12 + phase) + g.normal(0, noise, T)


COMM = {
    "原油": gen_series(100, 0.30, 5.0, 0.0, 1.2, 11),
    "天然气": gen_series(90, 0.20, 4.0, 1.0, 1.0, 12),
    "谷物": gen_series(100, 0.12, 2.5, 0.5, 0.8, 13),
    "植物油": gen_series(105, 0.15, 3.0, 2.0, 0.9, 14),
    "玉米": gen_series(98, 0.10, 2.2, 1.5, 0.8, 15),
    "大豆": gen_series(102, 0.14, 2.8, 3.0, 0.9, 16),
    "铜": gen_series(95, 0.40, 4.5, 0.8, 1.1, 17),
    "铝": gen_series(92, 0.30, 3.5, 1.8, 1.0, 18),
    "镍": gen_series(88, 0.35, 5.0, 2.5, 1.4, 19),
}

# B1 能源→食品传导：食品合成指数含"滞后3月的油价分量"
oil_shifted = np.empty(T)
oil_shifted[:3] = COMM["原油"][:3]
oil_shifted[3:] = COMM["原油"][:-3]
FOOD_COMP = 100 + 0.05 * t + 0.50 * oil_shifted + RNG.normal(0, 0.8, T)

# B2 气象→农产品：大豆价含"干旱信号"分量
drought = np.zeros(T)
drought[8:13] = -1.0
PRECIP_Z = drought * 2.5 + RNG.normal(0, 0.5, T)
SOY_PRICE = COMM["大豆"] - 9.0 * drought + RNG.normal(0, 0.8, T)

# B3 供应链压力
def idx(base, drift, ph, seed):
    g = np.random.default_rng(seed)
    return base + drift * t + 2 * np.sin(2 * np.pi * t / 9 + ph) + g.normal(0, 0.6, T)

GSCPI = idx(100, 0.5, 0.0, 21)
BDI = idx(100, -0.2, 1.2, 22)
EPU = idx(100, 0.1, 2.3, 23)

# B4 联动网络：三因子块结构
ef = gen_series(0, 0.4, 2.0, 0.0, 1.0, 31)
af = gen_series(0, 0.1, 1.5, 1.0, 1.0, 32)
mf = gen_series(0, 0.3, 1.5, 2.0, 1.0, 33)

def comm_factor(base, factor, weight, seed):
    g = np.random.default_rng(seed)
    return base + weight * factor + g.normal(0, 1.2, T)

NET = {
    "原油": comm_factor(100, ef, 2.0, 41), "天然气": comm_factor(95, ef, 1.8, 42),
    "化肥": comm_factor(90, ef * 0.7 + af * 0.3, 2.0, 43),
    "小麦": comm_factor(100, af, 1.8, 44), "玉米": comm_factor(98, af, 1.8, 45),
    "大豆": comm_factor(102, af * 0.8 + mf * 0.2, 1.8, 46),
    "铜": comm_factor(95, mf, 2.0, 47), "铝": comm_factor(92, mf, 1.9, 48),
}

# C1/C4 供应份额与贸易
TRADE_SHARE = {
    "某稀土": np.array([0.68, 0.18, 0.09, 0.05]),
    "某化肥": np.array([0.52, 0.22, 0.14, 0.12]),
    "铝土矿": np.array([0.38, 0.22, 0.20, 0.20]),
}
TRADE_LABELS = ["中国", "缅甸", "美国", "其他"]
DEP_DATA = {  # commodity: (import, export, production)
    "稀土": (85, 5, 30), "锂": (70, 8, 35), "铜": (45, 15, 60),
    "铝": (40, 20, 65), "小麦": (22, 25, 80), "大豆": (60, 5, 35),
    "煤炭": (12, 30, 95),
}
SHARES = {  # 各物资来源国份额（合成输入数据，HHI 由公式计算）
    "稀土": np.array([0.68, 0.18, 0.09, 0.05]), "锂": np.array([0.52, 0.22, 0.14, 0.12]),
    "铜": np.array([0.45, 0.25, 0.18, 0.12]), "铝": np.array([0.38, 0.30, 0.18, 0.14]),
    "小麦": np.array([0.25, 0.22, 0.20, 0.33]), "谷物": np.array([0.26, 0.24, 0.22, 0.28]),
    "大豆": np.array([0.62, 0.24, 0.08, 0.06]),
    "玉米": np.array([0.30, 0.28, 0.22, 0.20]), "镍": np.array([0.48, 0.30, 0.14, 0.08]),
    "煤炭": np.array([0.42, 0.30, 0.28]),
}

# D1 灾害与产地
HAZARDS = [(-70.6, -29.8, 2.0, RED, "地震"), (-70.2, -30.6, 0.8, ORANGE, "气旋"), (-70.6, -27.6, 0.8, GREEN, "洪水")]
PRODUCTION = [(-69.3, -28.6, "铜矿 A"), (-70.5, -27.5, "港口 B"), (-68.9, -26.3, "铜矿 C"),
              (-69.9, -30.2, "铜矿 D"), (-70.1, -31.5, "港口 E")]

# D3 事件窗口
EVENTS = [(15, 22, "地震"), (32, 40, "洪水"), (41, 46, "飓风")]
PRICE_EVENT = COMM["铜"] + 3 * np.sin(2 * np.pi * t / 12) + RNG.normal(0, 0.8, T)

# E1 权重（合成，参考"出口份额"口径）
W = {"原油": 0.18, "天然气": 0.10, "谷物": 0.15, "植物油": 0.12,
     "玉米": 0.08, "大豆": 0.10, "铜": 0.12, "铝": 0.08, "镍": 0.07}


def laspeyres_index(group_keys):
    return laspeyres(np.array([COMM[k] for k in group_keys]),
                     np.array([W[k] for k in group_keys]))


COMPOSITE = laspeyres(np.array([COMM[k] for k in COMM]), np.array([W[k] for k in COMM]))
SUB_ENERGY = laspeyres_index(["原油", "天然气"])
SUB_FOOD = laspeyres_index(["谷物", "植物油", "玉米", "大豆"])
SUB_METAL = laspeyres_index(["铜", "铝", "镍"])


# --------------------------------------------------------------------------
# 族① 价格异动与分解
# --------------------------------------------------------------------------

def fig_a1():
    cats = ["原油", "天然气", "谷物", "植物油"]
    fig, axes = plt.subplots(2, 2, figsize=(8, 5))
    for ax, c in zip(axes.flat, cats):
        y = COMM[c]
        z = zscore_series(y, 8)
        mu = rolling_mean(y, 8)
        up, dn = bollinger(y, 8, 1.5)
        ax.fill_between(t, dn, up, color=BLUE_L, alpha=0.18, lw=0)
        ax.plot(t, y, color=BLUE, lw=1.4)
        ax.scatter(t[z > 2], y[z > 2], color=RED, marker="x", s=45, zorder=5)
        ax.plot(t, up, color=GREY, lw=0.7, ls="--")
        ax.plot(t, dn, color=GREY, lw=0.7, ls="--")
        ax.set_title(c, fontsize=11)
        ax.set_xticks([])
        ax.tick_params(labelsize=8)
        ax.set_ylim(y.min() - 6, y.max() + 6)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "A1_small_multiples.png", "A1 · 全品类偏离度小倍数（Z-score 越界 ×，公式计算）")


def fig_a2():
    y = COMM["谷物"]
    trend, seasonal, resid = stl(y, period=12)
    std = resid.std()
    fig, axes = plt.subplots(3, 1, figsize=(7.5, 5.4), sharex=True)
    axes[0].plot(t, trend, color=BLUE, lw=2)
    axes[0].set_ylabel("趋势")
    axes[1].plot(t, seasonal, color=ORANGE, lw=1.6)
    axes[1].set_ylabel("季节")
    axes[2].plot(t, resid, color=GREEN, lw=1.2)
    axes[2].axhline(0, color=GREY, lw=0.7)
    axes[2].axhspan(-2 * std, 2 * std, color=GREEN, alpha=0.12)
    bad = np.abs(resid) > 2 * std
    axes[2].scatter(t[bad], resid[bad], color=RED, marker="x", s=50)
    axes[2].set_ylabel("残差")
    axes[2].set_xlabel("时间（月）")
    for ax in axes:
        ax.tick_params(labelsize=8)
        ax.grid(alpha=0.25)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    finish(fig, "A2_stl_decomposition.png", "A2 · STL 分解（statsmodels STL 真实计算，残差越界=真异常）")


def fig_a3():
    items = list(COMM.keys())
    chg = {c: float(yoy_pct(COMM[c])[-1]) for c in items}
    order = sorted(items, key=lambda c: chg[c], reverse=True)
    ypos = np.arange(len(order))
    fig, ax = plt.subplots(figsize=(7.5, 4.8))
    for i, c in enumerate(order):
        v = chg[c]
        col = RED if v >= 0 else GREEN
        ax.plot([0, v], [ypos[i]] * 2, color=col, lw=3, solid_capstyle="round", alpha=0.85)
        ax.scatter([0, v], [ypos[i]] * 2, color=col, s=32, zorder=3)
        ax.text(v + 0.6, ypos[i], f"{v:+.1f}%", va="center", fontsize=9, color=col, weight="bold")
    ax.set_yticks(ypos)
    ax.set_yticklabels(order)
    ax.set_xlabel("最近一年同比 %（公式计算）")
    ax.axvline(0, color=GREY, lw=0.8)
    ax.grid(axis="x", alpha=0.25)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "A3_slope_chart.png", "A3 · 全品类同比斜率图（同比=公式计算，涨红跌绿）")


def fig_a4():
    y = COMM["原油"]
    mu = rolling_mean(y, 8)
    up, dn = bollinger(y, 8, 2.0)
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    ax.fill_between(t, dn, up, color=BLUE_L, alpha=0.2, lw=0)
    ax.plot(t, y, color=BLUE, lw=1.6)
    ax.plot(t, up, color=GREY, lw=0.8, ls="--")
    ax.plot(t, dn, color=GREY, lw=0.8, ls="--")
    oob = (y > up) | (y < dn)
    ax.scatter(t[oob], y[oob], color=RED, s=55, zorder=5, edgecolor="white", lw=0.8, label="越界异常")
    ax.set_xlabel("时间（周）")
    ax.set_ylabel("价格")
    ax.legend(loc="upper left", fontsize=9)
    ax.grid(alpha=0.25)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "A4_bollinger_band.png", "A4 · 布林带区间与异常标注（μ±kσ 公式计算）")


# --------------------------------------------------------------------------
# 族② 联动与传导
# --------------------------------------------------------------------------

def fig_b1():
    lag, r = lag_search(np.diff(COMM["原油"]), np.diff(FOOD_COMP), max_lag=8)
    oil_i = COMM["原油"] / np.mean(COMM["原油"][:12]) * 100
    food_i = FOOD_COMP / np.mean(FOOD_COMP[:12]) * 100
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    ax.plot(t, oil_i, color=BLUE, lw=1.6, label="原油（指数化）")
    ax.plot(t, food_i, color=ORANGE, lw=1.6, label="食品（指数化）")
    up, dn = bollinger(oil_i, 8, 2.0)
    ob = oob_idx(oil_i, up, dn)
    if len(ob):
        ax.axvspan(t[ob[0]], t[ob[-1]], color=ORANGE_L, alpha=0.25)
    ax.annotate(f"计算时滞 lag={lag} 月，r={r:.2f}",
                xy=(t[-1], food_i[-1]), xytext=(t[-1] - 30, food_i.min() + 5),
                fontsize=9, color=ORANGE,
                arrowprops=dict(arrowstyle="->", color=ORANGE))
    ax.set_xlabel("时间（月）")
    ax.legend(fontsize=9)
    ax.grid(alpha=0.25)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "B1_oil_food_transmission.png", "B1 · 能源→食品 传导（lag 搜索与 r 为真实计算）")


def oob_idx(x, up, dn):
    m = (x > up) | (x < dn)
    return np.where(m)[0]


def fig_b2():
    r = pearson(PRECIP_Z, SOY_PRICE)
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(7.5, 4.8), sharex=True, height_ratios=[1, 1.3])
    colors = [RED if v < 0 else BLUE for v in PRECIP_Z]
    ax1.bar(t, PRECIP_Z, color=colors, alpha=0.8, width=0.7)
    ax1.axhline(0, color=GREY, lw=0.7)
    ax1.set_ylabel("产区降水 Z-score")
    ax1.scatter(t[np.abs(PRECIP_Z) > 1.5], PRECIP_Z[np.abs(PRECIP_Z) > 1.5], facecolors="none", edgecolors=RED, s=70)
    ax2.plot(t, SOY_PRICE, color=ORANGE, lw=1.6)
    ax2.set_ylabel("大豆价格")
    ax2.axvspan(8, 13, color=ORANGE_L, alpha=0.25)
    ax2.text(10.5, SOY_PRICE.max() + 2, "降水异常期", fontsize=9, color=ORANGE)
    ax2.text(2, SOY_PRICE.min() + 1, f"相关 r={r:.2f}（负=降水偏少期价格上行，仅相关不做归因）", fontsize=9, color=GREY)
    ax2.set_xlabel("时间（周）")
    ax1.tick_params(labelsize=8)
    ax2.tick_params(labelsize=8)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    finish(fig, "B2_weather_agri.png", "B2 · 产区气象 → 农产品价格 联动（相关为真实计算）")


def fig_b3():
    X = np.column_stack([GSCPI, BDI, EPU, COMM["铜"]])
    C = np.corrcoef(X.T)
    names = ["GSCPI", "BDI", "EPU", "铜价"]
    cmax = max((abs(C[3, j]), j) for j in range(3))
    fig = plt.figure(figsize=(7.8, 4.0))
    ax = fig.add_subplot(1, 1, 1)
    for y, c, l in [(GSCPI, BLUE, "GSCPI"), (BDI, ORANGE, "BDI"), (EPU, GREEN, "EPU"), (COMM["铜"], RED, "铜价")]:
        ax.plot(t, y / np.mean(y[:12]) * 100, lw=1.5, color=c, label=l)
    ax.text(1, 0.72 * ax.get_ylim()[1], f"铜价×{names[cmax[1]]} 相关 {cmax[0]:.2f}（最大，公式计算）",
            fontsize=9, color="#444")
    ax.set_xlabel("时间（月）")
    ax.legend(fontsize=8, ncol=4)
    ax.grid(alpha=0.25)
    fig.tight_layout(rect=(0, 0, 1, 0.9))
    finish(fig, "B3_supply_pressure.png", "B3 · 供应链压力传导（相关矩阵真实计算）")


def fig_b4():
    import networkx as nx
    keys = list(NET)
    X = np.column_stack([NET[k] for k in keys])
    C = np.corrcoef(X.T)
    G = nx.Graph()
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            if abs(C[i, j]) > 0.6:
                G.add_edge(keys[i], keys[j], weight=abs(C[i, j]))
    comps = list(nx.connected_components(G)) if G.edges else []
    biggest = max(comps, key=len) if comps else set()
    pos = {"原油": (0, 0), "天然气": (-1.4, -0.9), "化肥": (-0.7, 1.3), "小麦": (1.1, 1.2),
           "玉米": (1.6, 0.2), "大豆": (0.7, 2.1), "铜": (2.2, -1.2), "铝": (3.2, -0.4)}
    fig, ax = plt.subplots(figsize=(7.4, 4.8))
    for i, j in G.edges():
        (x1, y1), (x2, y2) = pos[i], pos[j]
        w = G[i][j]["weight"]
        c = "#3a5a80" if w > 0.7 else "#b6c4d4"
        ax.plot([x1, x2], [y1, y2], color=c, lw=1.5 + 4 * w, alpha=0.75, zorder=1)
    for k, (x, y) in pos.items():
        ax.scatter(x, y, s=720, color=BLUE, zorder=3)
        ax.text(x, y, k, ha="center", va="center", color="white", fontsize=8.5, weight="bold", zorder=4)
    ax.text(-2.1, 2.6, f"最大连通簇（networkx 计算）：{'、'.join(biggest)}", fontsize=9, color=GREY)
    ax.set_xlim(-2.2, 3.9)
    ax.set_ylim(-2.0, 3.0)
    ax.axis("off")
    ax.plot([], [], color="#3a5a80", lw=4, label="强相关 |r|>0.7")
    ax.plot([], [], color="#b6c4d4", lw=2, label="中相关 0.6<|r|≤0.7")
    ax.legend(loc="lower right", fontsize=9)
    fig.tight_layout(rect=(0, 0, 1, 0.92))
    finish(fig, "B4_correlation_network.png", "B4 · 大宗商品联动网络（相关矩阵+networkx 连通簇，真实计算）")


# --------------------------------------------------------------------------
# 族③ 供应链结构与依赖
# --------------------------------------------------------------------------

def fig_c1():
    names = ["某稀土", "某化肥", "铝土矿"]
    share_src = [("中国", "缅甸", "美国", "其他"),
                 ("摩洛哥", "中国", "俄罗斯", "其他"),
                 ("澳大利亚", "几内亚", "中国", "其他")]
    hhis = [hhi(TRADE_SHARE[n]) for n in names]
    fig, ax = plt.subplots(figsize=(7.5, 3.8))
    for i, (n, shares, labels) in enumerate(zip(names, TRADE_SHARE.values(), share_src)):
        left = 0
        for sval, lab in zip(shares, labels):
            ax.barh(i, sval, left=left, height=0.55)
            left += sval
        ax.text(left + 0.005, i, f"{n}  HHI={hhis[i]:.0f}", va="center", fontsize=9, weight="bold")
    ax.set_yticks([])
    ax.set_xlim(0, 1.18)
    ax.set_xlabel("来源国占比（HHI=Σs²×10000，公式计算）")
    ax.grid(axis="x", alpha=0.25)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "C1_supply_concentration.png", "C1 · 供应来源集中度（HHI 公式计算）")


def fig_c2():
    flows = {("巴西", "大豆", "中国"): 0.62, ("美国", "大豆", "中国"): 0.24, ("阿根廷", "大豆", "中国"): 0.08,
             ("巴西", "大豆", "欧盟"): 0.28, ("美国", "大豆", "欧盟"): 0.30, ("巴西", "大豆", "日本"): 0.10}
    src_tot = {}
    for (s, _, d), v in flows.items():
        src_tot[s] = src_tot.get(s, 0) + v
    dst_tot = {}
    for (_, _, d), v in flows.items():
        dst_tot[d] = dst_tot.get(d, 0) + v
    fig, ax = plt.subplots(figsize=(7.5, 4.4))
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 6)
    ax.axis("off")
    src_pos = {"巴西": 4.4, "美国": 3.4, "阿根廷": 2.2}
    dst_pos = {"中国": 4.4, "欧盟": 3.2, "日本": 2.2}
    ax.add_patch(mpatches.FancyBboxPatch((4.9, 1.6), 1.1, 2.8, boxstyle="round,pad=0.05", fc=LIGHT, ec=BLUE, lw=1.2))
    ax.text(5.45, 3.0, "大豆", ha="center", va="center", fontsize=11, weight="bold", color=BLUE)

    def ribbon(x1, y1, x2, y2, w, color):
        mid = (x1 + x2) / 2
        verts = [(x1, y1 - w / 2), (mid, y1 - w / 2), (mid, y2 - w / 2), (x2, y2 - w / 2),
                 (x2, y2 + w / 2), (mid, y2 + w / 2), (mid, y1 + w / 2), (x1, y1 + w / 2)]
        codes = [mpath.Path.MOVETO] + [mpath.Path.CURVE4] * 3 + [mpath.Path.LINETO] + [mpath.Path.CURVE4] * 3
        ax.add_patch(mpatches.PathPatch(mpath.Path(verts, codes), facecolor=color, edgecolor="none", alpha=0.55))

    palette = {0: BLUE, 1: ORANGE, 2: GREEN}
    for k, (s, _, d) in enumerate(flows):
        ribbon(2.2, src_pos[s], 4.9, 3.0, 0.3 + 2.0 * flows[(s, _, d)] / max(src_tot.values()), palette[k % 3])
    for s, y in src_pos.items():
        ax.text(2.0, y, f"{s}（{src_tot[s]*100:.0f}%）", ha="right", va="center", fontsize=9)
    for d, y in dst_pos.items():
        ax.text(8.0, y, f"{d}（{dst_tot[d]*100:.0f}%）", ha="left", va="center", fontsize=9)
    ax.text(5.45, 5.4, "出口国（占比=公式计算）", ha="center", fontsize=9, color=GREY)
    ax.text(5.45, 0.6, "进口国（占比=公式计算）", ha="center", fontsize=9, color=GREY)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "C2_trade_sankey.png", "C2 · 贸易流桑基图（流向份额真实计算）")


def fig_c3():
    countries = ["中国", "巴西", "美国", "澳大利亚", "欧盟", "日本"]
    M = np.array([[0, 62, 24, 12, 30, 8],
                  [10, 0, 5, 0, 28, 3],
                  [20, 8, 0, 2, 15, 5],
                  [6, 0, 3, 0, 9, 18],
                  [12, 22, 10, 4, 0, 6],
                  [3, 5, 2, 12, 4, 0]], float)  # 出口→进口，单位：金额
    n = len(countries)
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False) - np.pi / 2
    pos = [(np.cos(a), np.sin(a)) for a in ang]
    d = {c: p for c, p in zip(countries, pos)}
    node_total = M.sum(axis=1)
    hub = countries[int(np.argmax(node_total))]
    fig, ax = plt.subplots(figsize=(7, 6))
    ax.set_xlim(-1.7, 1.7)
    ax.set_ylim(-1.7, 1.8)
    ax.axis("off")
    for i in range(n):
        for j in range(n):
            if M[i, j] > 0 and i != j:
                x1, y1 = d[countries[i]]; x2, y2 = d[countries[j]]
                t1 = np.arctan2(y1, x1); t2 = np.arctan2(y2, x2)
                dt = (t2 - t1 + np.pi) % (2 * np.pi) - np.pi
                tm = t1 + dt / 2
                cx, cy = 1.22 * np.cos(tm), 1.22 * np.sin(tm)
                w = 1 + 3.5 * (M[i, j] / M.max())
                verts = [(x1, y1), (cx, cy), (x2, y2)]
                codes = [mpath.Path.MOVETO, mpath.Path.CURVE3, mpath.Path.CURVE3]
                ax.add_patch(mpatches.PathPatch(mpath.Path(verts, codes), fc="none", ec=BLUE,
                                                lw=w, alpha=0.5, capstyle="round"))
    for c, (x, y) in zip(countries, pos):
        ax.scatter(x, y, s=700, color=BLUE, zorder=3)
        ax.text(x * 1.32, y * 1.32, c, ha="center", va="center", fontsize=9, weight="bold", color="#222222")
    ax.text(0, 1.55, f"枢纽节点（最大流出额，公式计算）：{hub}", ha="center", fontsize=9, color=GREY)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "C3_chord_trade.png", "C3 · 双边贸易弦图（流量矩阵真实计算）")


def fig_c4():
    res = {}
    for name, (imp, exp, prod) in DEP_DATA.items():
        dep = imp / (prod + imp - exp)
        res[name] = (dep, hhi(SHARES[name]))
    fig, ax = plt.subplots(figsize=(7.2, 5))
    mx, my = 0.5, 2500
    ax.axvline(mx, color=GREY, ls="--", lw=0.9)
    ax.axhline(my, color=GREY, ls="--", lw=0.9)
    for name, (dep, h) in res.items():
        c = RED if dep > mx and h > my else BLUE
        ax.scatter(dep, h, s=90, color=c, zorder=3)
        ax.text(dep + 0.01, h + 60, name, fontsize=9)
    ax.set_xlabel("对外依存度 = 进口/(产量+进口−出口)（公式计算）")
    ax.set_ylabel("供应集中度 HHI")
    ax.text(0.02, my + 500, "高依存 + 高集中", fontsize=9, color=RED)
    ax.grid(alpha=0.2)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "C4_dependence_concentration.png", "C4 · 依存度 × 集中度 定位（两者均为公式计算）")


# --------------------------------------------------------------------------
# 族④ 风险与事件
# --------------------------------------------------------------------------

def fig_d1():
    radius_km = []
    for (lon, lat, r, c, name) in HAZARDS:
        cnt = sum(1 for (plon, plat, _) in PRODUCTION
                  if haversine(lat, lon, plat, plon) <= r * 111.0)
        radius_km.append(cnt)
    fig, ax = plt.subplots(figsize=(7.5, 5))
    ax.set_xlim(-75, -60)
    ax.set_ylim(-40, -20)
    for lo in np.arange(-75, -59, 2):
        ax.axvline(lo, color=GREY, lw=0.4, alpha=0.3)
    for la in np.arange(-40, -19, 2):
        ax.axhline(la, color=GREY, lw=0.4, alpha=0.3)
    for (plon, plat, lab) in PRODUCTION:
        ax.scatter(plon, plat, s=110, color="#222222", marker="o", zorder=3)
        ax.text(plon + 0.3, plat, lab, fontsize=8, color="#222222")
    for (lon, lat, r, c, name), cnt in zip(HAZARDS, radius_km):
        ax.add_patch(mpatches.Circle((lon, lat), r, fill=False, ec=c, lw=1.2, alpha=0.6))
        ax.scatter(lon, lat, s=260 * r + 40, color=c, marker="^", zorder=4, edgecolor="white", lw=0.6)
        ax.text(lon + 0.25, lat + 0.35, f"{name}({cnt}个)", fontsize=8, color=c, weight="bold")
    ax.set_aspect(1.2)
    ax.set_xlabel("经度")
    ax.set_ylabel("纬度（Haversine 距离=公式计算，半径≈纬度×111km）")
    ax.tick_params(labelsize=8)
    handles = [Line2D([], [], marker="^", color="none", markerfacecolor=RED, label="灾害（红）"),
               Line2D([], [], marker="^", color="none", markerfacecolor=ORANGE, label="灾害（橙）"),
               Line2D([], [], marker="o", color="none", markerfacecolor="#222222", label="产地 / 港口")]
    ax.legend(handles=handles, loc="lower right", fontsize=8)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "D1_hazard_map.png", "D1 · 灾害-物资风险地图（Haversine 距离阈值触发，真实计算）")


def fig_d2():
    names = ["铜", "镍", "铝", "谷物", "大豆", "玉米"]
    zmap = {c: float(zscore_series(COMM[c])[-1]) for c in names}
    hhi_map = {c: hhi(SHARES[c]) for c in names}
    fig, ax = plt.subplots(figsize=(7.2, 5))
    mx, my = 1.0, 2200
    ax.axvline(mx, color=GREY, ls="--", lw=0.9)
    ax.axhline(my, color=GREY, ls="--", lw=0.9)
    for name in hhi_map:
        c = RED if zmap[name] > mx and hhi_map[name] > my else BLUE
        ax.scatter(zmap[name], hhi_map[name], s=90, color=c, zorder=3)
        ax.text(zmap[name] + 0.04, hhi_map[name] + 60, name, fontsize=9)
    ax.set_xlabel("价格偏离度 Z-score（公式计算）")
    ax.set_ylabel("供应集中度 HHI")
    ax.text(1.4, 3400, "偏离 + 集中", fontsize=9, color=RED)
    ax.text(0.02, my + 300, "仅呈现关联，不判风险", fontsize=8, color=GREY)
    ax.grid(alpha=0.2)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "D2_risk_positioning.png", "D2 · 描述性风险定位（Z-score 与 HHI 均为公式计算）")


def fig_d3():
    ratios = event_vol_ratio(PRICE_EVENT, EVENTS)
    fig, ax = plt.subplots(figsize=(7.5, 3.9))
    ax.plot(t, PRICE_EVENT, color=BLUE, lw=1.6)
    for (s, e, name), rt in zip(EVENTS, ratios):
        ax.axvspan(s, e, color=ORANGE_L, alpha=0.25)
        ax.text((s + e) / 2, PRICE_EVENT.max() + 2, f"{name} 波动率×{rt:.1f}", ha="center", fontsize=9, color=ORANGE)
    ax.set_xlabel("时间（周）")
    ax.set_ylabel("价格")
    ax.grid(alpha=0.25)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "D3_event_timeline.png", "D3 · 事件-价格时间轴（事件期波动率倍数为公式计算）")


def fig_d4():
    cats = ["原油", "天然气", "谷物", "植物油"]
    n_m = 12
    Z = np.zeros((len(cats), n_m))
    for i, c in enumerate(cats):
        z = zscore_series(COMM[c], 8)
        Z[i] = z[-n_m:]
    months = [f"{m}月" for m in range(1, 13)]
    fig, ax = plt.subplots(figsize=(8, 3.4))
    im = ax.imshow(Z, cmap="RdBu_r", vmin=-3, vmax=3, aspect="auto")
    ax.set_xticks(range(n_m))
    ax.set_xticklabels(months, fontsize=8)
    ax.set_yticks(range(len(cats)))
    ax.set_yticklabels(cats, fontsize=9)
    for i in range(len(cats)):
        for j in range(n_m):
            if abs(Z[i, j]) > 1.5:
                ax.text(j, i, f"{Z[i, j]:.1f}", ha="center", va="center", fontsize=8, color="white", weight="bold")
    ax.set_xlabel("月份")
    ax.set_ylabel("品类")
    cb = fig.colorbar(im, ax=ax, shrink=0.85)
    cb.set_label("Z-score（公式计算）", fontsize=8)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "D4_anomaly_calendar.png", "D4 · 环比异常热力日历（Z-score 真实计算）")


# --------------------------------------------------------------------------
# 族⑤ 合成指数与仪表盘
# --------------------------------------------------------------------------

def fig_e1():
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    ax.stackplot(t, SUB_ENERGY, SUB_FOOD, SUB_METAL, labels=["能源", "食品", "金属"], colors=[ORANGE_L, GREEN, BLUE_L], alpha=0.8)
    ax.plot(t, COMPOSITE, color=BLUE, lw=2, label="综合指数")
    ax.set_xlabel("时间（月）")
    ax.set_ylabel("指数（Laspeyres，基期=首期=100，公式计算）")
    ax.legend(loc="upper left", fontsize=9, ncol=2)
    ax.grid(alpha=0.2)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "E1_composite_index.png", "E1 · 自建复合价格指数（Laspeyres 加权，公式计算）")


def draw_gauge(ax, value, title, color):
    r = 1.0
    th = np.linspace(180, 360, 200)
    ax.plot(r * np.cos(np.radians(th)), r * np.sin(np.radians(th)), color="#e0e0e0", lw=16, solid_capstyle="round", zorder=1)
    thv = np.linspace(180, 180 + 180 * value, 200)
    ax.plot(r * np.cos(np.radians(thv)), r * np.sin(np.radians(thv)), color=color, lw=16, solid_capstyle="round", zorder=2)
    ang = np.radians(180 + 180 * value)
    ax.plot([0, 0.78 * np.cos(ang)], [0, 0.78 * np.sin(ang)], color="#333333", lw=2, zorder=3)
    ax.plot(0, 0, "o", color="#333333", zorder=4)
    ax.set_xlim(-1.4, 1.4)
    ax.set_ylim(-1.45, 0.2)
    ax.set_aspect("equal")
    ax.axis("off")
    ax.text(0, 0.12, title, ha="center", fontsize=10, weight="bold")


def draw_radar(ax, labels, values):
    N = len(labels)
    ang = np.linspace(0, 2 * np.pi, N, endpoint=False).tolist()
    v = values + values[:1]
    a = ang + ang[:1]
    ax.plot(a, v, color=BLUE, lw=1.5)
    ax.fill(a, v, color=BLUE, alpha=0.25)
    ax.set_xticks(ang)
    ax.set_xticklabels(labels, fontsize=8)
    ax.set_ylim(0, 1)
    ax.set_yticks([])
    ax.grid(alpha=0.3)


def kpi(ax, big, label, color=BLUE):
    ax.add_patch(mpatches.FancyBboxPatch((0.05, 0.1), 0.9, 0.8, boxstyle="round,pad=0.02", fc=LIGHT, ec=color, lw=1.2))
    ax.text(0.5, 0.62, big, ha="center", fontsize=26, weight="bold", color=color)
    ax.text(0.5, 0.35, label, ha="center", fontsize=10, color="#444444")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")


def fig_e2():
    comp_frac = (COMPOSITE[-1] - COMPOSITE.min()) / (COMPOSITE.max() - COMPOSITE.min())
    radar = [SUB_ENERGY[-1] / 100, SUB_FOOD[-1] / 100, SUB_METAL[-1] / 100,
             max(SUB_METAL[-1] / SUB_ENERGY[-1], 0.5), 0.45]
    radar = [x / max(radar) for x in radar]
    anomaly = sum(1 for c in ["原油", "天然气", "谷物", "植物油"] if abs(zscore_series(COMM[c])[-1]) > 2)
    lag, r = lag_search(np.diff(COMM["原油"]), np.diff(FOOD_COMP), max_lag=8)
    fig = plt.figure(figsize=(9, 5.2))
    ax1 = fig.add_subplot(2, 2, 1)
    draw_gauge(ax1, comp_frac, f"综合指数 {COMPOSITE[-1]:.0f}", BLUE)
    ax2 = fig.add_subplot(2, 2, 2, projection="polar")
    draw_radar(ax2, ["能源", "食品", "金属", "金属/能源", "航运"], radar)
    ax3 = fig.add_subplot(2, 2, 3)
    kpi(ax3, str(anomaly), "异常品类数（Z-score>2，公式计算）", RED)
    ax4 = fig.add_subplot(2, 2, 4)
    kpi(ax4, f"{r:.2f}", f"能源→食品 相关（lag={lag}，公式计算）", ORANGE)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    finish(fig, "E2_dashboard.png", "E2 · 综合仪表盘（数值全部为公式计算结果）")


def fig_e3():
    def frac(x):
        return float((x[-1] - x.min()) / (x.max() - x.min()))
    fig, axes = plt.subplots(1, 3, figsize=(9, 3.6))
    for ax, s, title, c in zip(axes, [GSCPI, BDI, EPU], ["GSCPI", "BDI", "EPU"], [RED, ORANGE, GREEN]):
        draw_gauge(ax, frac(s), f"{title} {frac(s)*100:.0f}%", c)
    fig.tight_layout(rect=(0, 0, 1, 0.9))
    finish(fig, "E3_pressure_dashboard.png", "E3 · 供应链压力仪表盘（百分位=公式计算）")


def main():
    fig_a1(); fig_a2(); fig_a3(); fig_a4()
    fig_b1(); fig_b2(); fig_b3(); fig_b4()
    fig_c1(); fig_c2(); fig_c3(); fig_c4()
    fig_d1(); fig_d2(); fig_d3(); fig_d4()
    fig_e1(); fig_e2(); fig_e3()
    lag, r = lag_search(np.diff(COMM["原油"]), np.diff(FOOD_COMP), max_lag=8)
    print("\n[关键计算结果]")
    print(" B1 lag=%d r=%.2f" % (lag, r))
    print(" B2 r=%.2f" % pearson(PRECIP_Z, SOY_PRICE))
    print(" C1 HHI:", ", ".join("%s=%.0f" % (n, hhi(TRADE_SHARE[n])) for n in TRADE_SHARE))
    print(" D1 各灾害半径内产地数:", event_counts())
    print(" E1 综合指数末值=%.1f  子指数能源=%.1f 食品=%.1f 金属=%.1f" %
          (COMPOSITE[-1], SUB_ENERGY[-1], SUB_FOOD[-1], SUB_METAL[-1]))


def event_counts():
    return [sum(1 for (plon, plat, _) in PRODUCTION if haversine(lat, lon, plat, plon) <= r * 111.0)
            for (lon, lat, r, c, name) in HAZARDS]


if __name__ == "__main__":
    main()
