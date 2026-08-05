/**
 * 风险异常日历热力图 — 基于 2025-2026 真实灾害事件日期
 * 高亮日期对应实际重大灾害发生日, 风险指数反映灾害严重程度
 */

// 真实重大灾害事件 (日期 → 风险指数, 0-100)
const eventSpikes = {
  // 2025 年十大自然灾害
  '2025-01-07': 95,  // 西藏定日6.8级地震 (126死)
  '2025-02-08': 82,  // 四川筠连山体滑坡 (29死)
  '2025-05-20': 78,  // 贵州遵义暴雨洪涝
  '2025-06-18': 80,  // 湖南张家界暴雨洪涝
  '2025-06-22': 85,  // 贵州榕江暴雨洪涝
  '2025-07-22': 98,  // 北京河北严重暴雨洪涝 (全年最重, 151死, 633亿)
  '2025-07-28': 82,  // 内蒙古暴雨洪涝
  '2025-08-05': 80,  // 甘肃兰州暴雨洪涝
  '2025-09-22': 88,  // 台风桦加沙 (387万人受灾)
  '2025-10-05': 86,  // 台风麦德姆 (358万人受灾)
  // 2026 上半年
  '2026-05-17': 83,  // 贵州湖南重庆暴雨 (74死, 189亿)
  '2026-05-18': 78,  // 广西柳州5.2级地震
  '2026-06-16': 80,  // 青海海西6.3级地震
  '2026-06-29': 68,  // 四川宜宾高县5.5级地震
  // 市场重大波动日
  '2026-03-15': 75,  // WTI 原油突破 $90 关口
  '2026-04-20': 80,  // WTI 原油突破 $100 关口
  '2026-05-10': 72,  // 动力煤突破 850 元/吨
}

function generateYearData() {
  const now = new Date()
  const year = now.getFullYear()
  const month = now.getMonth() + 1
  const data = []
  const baseRisk = 25

  for (let m = 1; m <= 12; m++) {
    const daysInMonth = new Date(year, m, 0).getDate()
    const endDay = (m === month) ? now.getDate() : daysInMonth

    for (let d = 1; d <= endDay; d++) {
      const dateStr = `${year}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`
      // 季节性: 夏季(6-8月)洪涝台风高发, 冬季偏低
      const seasonal = 18 * Math.sin(((m - 1) / 12) * Math.PI * 2 + 2.5)
      // 检查是否为重大事件日
      const special = eventSpikes[dateStr] || 0
      // 前后几天也有余波
      let ripple = 0
      for (const [eventDate, risk] of Object.entries(eventSpikes)) {
        const evt = new Date(eventDate)
        const cur = new Date(dateStr)
        const diffDays = Math.abs((cur - evt) / (1000 * 60 * 60 * 24))
        if (diffDays > 0 && diffDays <= 3) {
          ripple = Math.max(ripple, risk * (1 - diffDays / 4) * 0.4)
        }
      }
      const noise = (Math.random() - 0.5) * 12
      const risk = Math.round(Math.max(3, Math.min(98, baseRisk + seasonal + noise + special + ripple)))
      data.push([dateStr, risk])
    }
  }
  return data
}

export const calendarData = generateYearData()

