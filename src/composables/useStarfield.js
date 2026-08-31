import { onMounted, onUnmounted } from 'vue'

export function useStarfield(canvasRef, { count = 100 } = {}) {
  let animationId = null
  let resizeHandler = null
  let stars = []

  function init() {
    const canvas = canvasRef.value
    if (!canvas) return
    const context = canvas.getContext('2d')
    if (!context) return

    function resize() {
      canvas.width = window.innerWidth
      canvas.height = window.innerHeight
    }
    resize()
    resizeHandler = resize
    window.addEventListener('resize', resize)

    stars = Array.from({ length: count }, () => ({
      x: Math.random() * canvas.width,
      y: Math.random() * canvas.height,
      r: Math.random() * 1.8 + 0.4,
      baseAlpha: Math.random() * 0.5 + 0.3,
      speed: Math.random() * 0.015 + 0.004,
      phase: Math.random() * Math.PI * 2,
    }))

    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    function animate() {
      context.clearRect(0, 0, canvas.width, canvas.height)
      for (const star of stars) {
        star.phase += star.speed
        const alpha = ((Math.sin(star.phase) + 1) / 2) * star.baseAlpha + 0.08
        context.beginPath()
        context.arc(star.x, star.y, star.r, 0, Math.PI * 2)
        context.fillStyle = `rgba(220, 240, 255, ${Math.min(alpha, 1)})`
        context.fill()
      }
      if (!reduceMotion) animationId = requestAnimationFrame(animate)
    }
    animate()
  }

  onMounted(init)
  onUnmounted(() => {
    if (animationId) cancelAnimationFrame(animationId)
    if (resizeHandler) window.removeEventListener('resize', resizeHandler)
    animationId = null
    resizeHandler = null
    stars = []
  })
}
