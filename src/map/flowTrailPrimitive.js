import * as Cesium from 'cesium'

export const FLOW_TRAIL_POINT_COUNT = 192
export const FLOW_TRAIL_LENGTH = 1 / 7
export const FLOW_TRAIL_MIN_DURATION = 6.5
export const FLOW_TRAIL_MAX_DURATION = 11
export const FLOW_TRAIL_PIXEL_SCALE = 1.35

const VERTEX_SHADER = `
in vec3 position3DHigh;
in vec3 position3DLow;
in float batchId;
in float progress;
in float routePhase;
in float routeSpeed;
in vec4 routeColor;
in float headSize;

uniform float u_time;
uniform float u_tailLength;
uniform float u_pixelRatio;
uniform float u_modeScale;
uniform float u_sizeScale;
uniform float u_motionEnabled;

out vec4 v_routeColor;
out float v_alpha;
out float v_tailProgress;

void main()
{
    vec4 p = czm_computePosition();
    float head = fract(routePhase + u_time * routeSpeed * u_motionEnabled);
    float distanceBehind = head - progress;
    float visible = step(0.0, distanceBehind) * step(distanceBehind, u_tailLength);
    float tailProgress = clamp(1.0 - distanceBehind / u_tailLength, 0.0, 1.0);
    float easedProgress = pow(tailProgress, 1.55);

    v_routeColor = routeColor;
    v_tailProgress = tailProgress;
    v_alpha = visible * mix(0.06, 0.95, pow(tailProgress, 1.8));
    // Denser sampling plus a slightly larger tail floor keeps long routes
    // visually connected without changing the bright head size.
    gl_PointSize = max(1.0, mix(1.15, headSize, easedProgress) * u_pixelRatio * u_modeScale * u_sizeScale);
    gl_Position = czm_modelViewProjectionRelativeToEye * p;
}
`

const FRAGMENT_SHADER = `
in vec4 v_routeColor;
in float v_alpha;
in float v_tailProgress;

void main()
{
    if (v_alpha <= 0.001) {
        discard;
    }

    vec2 centered = gl_PointCoord * 2.0 - 1.0;
    float radiusSquared = dot(centered, centered);
    if (radiusSquared > 1.0) {
        discard;
    }

    float softEdge = 1.0 - smoothstep(0.42, 1.0, radiusSquared);
    float core = 1.0 - smoothstep(0.0, 0.22, radiusSquared);
    vec3 huePreservingHighlight = min(vec3(1.0), v_routeColor.rgb * (1.0 + core * 0.2));
    float alpha = v_alpha * softEdge * mix(0.82, 1.0, v_tailProgress);
    out_FragColor = vec4(huePreservingHighlight, alpha * v_routeColor.a);
}
`

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value))
}

function finiteAmount(value) {
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 0
}

export function stableRoutePhase(value) {
  const text = String(value ?? '')
  let hash = 2166136261
  for (let index = 0; index < text.length; index += 1) {
    hash ^= text.charCodeAt(index)
    hash = Math.imul(hash, 16777619)
  }
  return (hash >>> 0) / 4294967296
}

export function flowTrailVisualAt(progress) {
  const normalized = clamp(Number(progress) || 0, 0, 1)
  return {
    alpha: 0.06 + (0.95 - 0.06) * Math.pow(normalized, 1.8),
    sizeFactor: Math.pow(normalized, 1.55),
  }
}

export function flowDurationForPositions(positions = []) {
  let distance = 0
  for (let index = 1; index < positions.length; index += 1) {
    distance += Cesium.Cartesian3.distance(positions[index - 1], positions[index])
  }
  return clamp(6.5 + distance / 4_000_000, FLOW_TRAIL_MIN_DURATION, FLOW_TRAIL_MAX_DURATION)
}

export function resampleCartesianPath(positions = [], pointCount = FLOW_TRAIL_POINT_COUNT) {
  const source = Array.isArray(positions) ? positions.filter(Boolean) : []
  const count = Math.max(2, Math.floor(pointCount))
  if (source.length < 2) return source.map(position => Cesium.Cartesian3.clone(position))

  const segmentLengths = []
  let totalLength = 0
  for (let index = 1; index < source.length; index += 1) {
    const length = Cesium.Cartesian3.distance(source[index - 1], source[index])
    segmentLengths.push(length)
    totalLength += length
  }
  if (!totalLength) return Array.from({ length: count }, () => Cesium.Cartesian3.clone(source[0]))

  const result = []
  let segmentIndex = 0
  let segmentStartDistance = 0
  for (let index = 0; index < count; index += 1) {
    const targetDistance = totalLength * (index / (count - 1))
    while (
      segmentIndex < segmentLengths.length - 1
      && targetDistance > segmentStartDistance + segmentLengths[segmentIndex]
    ) {
      segmentStartDistance += segmentLengths[segmentIndex]
      segmentIndex += 1
    }
    const segmentLength = segmentLengths[segmentIndex]
    const localFraction = segmentLength
      ? clamp((targetDistance - segmentStartDistance) / segmentLength, 0, 1)
      : 0
    result.push(Cesium.Cartesian3.lerp(
      source[segmentIndex],
      source[segmentIndex + 1],
      localFraction,
      new Cesium.Cartesian3(),
    ))
  }
  return result
}

export function buildFlowTrailGeometryData(routes = [], pointCount = FLOW_TRAIL_POINT_COUNT) {
  const pointsPerRoute = Math.max(2, Math.floor(pointCount))
  const normalizedRoutes = (Array.isArray(routes) ? routes : [])
    .filter(route => Array.isArray(route?.positions) && route.positions.length >= 2)
    .map(route => ({
      ...route,
      amount: finiteAmount(route.amount),
      sampledPositions: resampleCartesianPath(route.positions, pointsPerRoute),
    }))

  const amountLogs = normalizedRoutes.map(route => Math.log1p(route.amount))
  const minAmountLog = amountLogs.length ? Math.min(...amountLogs) : 0
  const maxAmountLog = amountLogs.length ? Math.max(...amountLogs) : 0
  const amountSpan = maxAmountLog - minAmountLog
  const vertexCount = normalizedRoutes.length * pointsPerRoute
  const positions = new Float64Array(vertexCount * 3)
  const progresses = new Float32Array(vertexCount)
  const phases = new Float32Array(vertexCount)
  const speeds = new Float32Array(vertexCount)
  const colors = new Float32Array(vertexCount * 4)
  const headSizes = new Float32Array(vertexCount)

  let vertexIndex = 0
  normalizedRoutes.forEach((route) => {
    const color = Cesium.Color.fromCssColorString(route.color || '#02fff6') || Cesium.Color.CYAN
    const amountRatio = amountSpan
      ? clamp((Math.log1p(route.amount) - minAmountLog) / amountSpan, 0, 1)
      : 0.5
    const headSize = 4.5 + Math.sqrt(amountRatio) * 1.5
    const phase = stableRoutePhase(route.id)
    const speed = 1 / flowDurationForPositions(route.sampledPositions)

    route.sampledPositions.forEach((position, pointIndex) => {
      const positionOffset = vertexIndex * 3
      positions[positionOffset] = position.x
      positions[positionOffset + 1] = position.y
      positions[positionOffset + 2] = position.z
      progresses[vertexIndex] = pointIndex / (route.sampledPositions.length - 1)
      phases[vertexIndex] = phase
      speeds[vertexIndex] = speed
      const colorOffset = vertexIndex * 4
      colors[colorOffset] = color.red
      colors[colorOffset + 1] = color.green
      colors[colorOffset + 2] = color.blue
      colors[colorOffset + 3] = color.alpha
      headSizes[vertexIndex] = headSize
      vertexIndex += 1
    })
  })

  return {
    routeCount: normalizedRoutes.length,
    pointCount: pointsPerRoute,
    vertexCount,
    positions,
    progresses,
    phases,
    speeds,
    colors,
    headSizes,
  }
}

export function prefersReducedMotion() {
  return typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

function geometryAttribute(componentDatatype, componentsPerAttribute, values) {
  return new Cesium.GeometryAttribute({
    componentDatatype,
    componentsPerAttribute,
    normalize: false,
    values,
  })
}

function createGeometry(data) {
  return new Cesium.Geometry({
    attributes: {
      position: geometryAttribute(Cesium.ComponentDatatype.DOUBLE, 3, data.positions),
      progress: geometryAttribute(Cesium.ComponentDatatype.FLOAT, 1, data.progresses),
      routePhase: geometryAttribute(Cesium.ComponentDatatype.FLOAT, 1, data.phases),
      routeSpeed: geometryAttribute(Cesium.ComponentDatatype.FLOAT, 1, data.speeds),
      routeColor: geometryAttribute(Cesium.ComponentDatatype.FLOAT, 4, data.colors),
      headSize: geometryAttribute(Cesium.ComponentDatatype.FLOAT, 1, data.headSizes),
    },
    primitiveType: Cesium.PrimitiveType.POINTS,
    boundingSphere: Cesium.BoundingSphere.fromVertices(data.positions),
  })
}

function createAppearance({ pixelRatio, mode, motionEnabled }) {
  const appearance = new Cesium.Appearance({
    translucent: true,
    closed: false,
    vertexShaderSource: VERTEX_SHADER,
    fragmentShaderSource: FRAGMENT_SHADER,
    renderState: Cesium.Appearance.getDefaultRenderState(true, false, {
      depthTest: { enabled: true },
      depthMask: false,
      blending: Cesium.BlendingState.ALPHA_BLEND,
    }),
  })
  appearance.uniforms = {
    u_time: 0,
    u_tailLength: FLOW_TRAIL_LENGTH,
    u_pixelRatio: pixelRatio,
    u_modeScale: mode === '2d' ? 0.9 : 1,
    u_sizeScale: FLOW_TRAIL_PIXEL_SCALE,
    u_motionEnabled: motionEnabled ? 1 : 0,
  }
  return appearance
}

export function createFlowTrailPrimitive(viewer) {
  let routes = []
  let mode = '3d'
  let visible = true
  let primitive = null
  let appearance = null
  let epoch = Cesium.JulianDate.clone(viewer.clock.currentTime)
  let motionReduced = prefersReducedMotion()
  const motionQuery = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-reduced-motion: reduce)')
    : null

  function removePrimitive() {
    if (primitive) viewer.scene.primitives.remove(primitive)
    primitive = null
    appearance = null
  }

  function rebuild() {
    removePrimitive()
    const data = buildFlowTrailGeometryData(routes)
    if (!data.vertexCount) {
      viewer.scene.requestRender?.()
      return data.routeCount
    }
    appearance = createAppearance({
      pixelRatio: Math.min(Number(window.devicePixelRatio) || 1, 2),
      mode,
      motionEnabled: !motionReduced,
    })
    primitive = new Cesium.Primitive({
      geometryInstances: new Cesium.GeometryInstance({ geometry: createGeometry(data) }),
      appearance,
      asynchronous: false,
      allowPicking: false,
      compressVertices: false,
      releaseGeometryInstances: true,
    })
    primitive.show = visible
    viewer.scene.primitives.add(primitive)
    epoch = Cesium.JulianDate.clone(viewer.clock.currentTime)
    viewer.scene.requestRender?.()
    return data.routeCount
  }

  function setRoutes(nextRoutes = []) {
    routes = Array.isArray(nextRoutes) ? nextRoutes : []
    return rebuild()
  }

  function setMode(nextMode) {
    const normalized = nextMode === '2d' ? '2d' : '3d'
    if (mode === normalized) return mode
    mode = normalized
    rebuild()
    return mode
  }

  function setVisible(nextVisible) {
    visible = Boolean(nextVisible)
    if (primitive) primitive.show = visible
    viewer.scene.requestRender?.()
    return visible
  }

  function onClockTick(clock) {
    if (!primitive || !appearance || !visible || motionReduced) return
    const elapsed = Cesium.JulianDate.secondsDifference(clock.currentTime, epoch)
    appearance.uniforms.u_time = elapsed
    viewer.scene.requestRender?.()
  }

  function onMotionPreferenceChange(event) {
    motionReduced = Boolean(event.matches)
    if (appearance) appearance.uniforms.u_motionEnabled = motionReduced ? 0 : 1
    epoch = Cesium.JulianDate.clone(viewer.clock.currentTime)
    viewer.scene.requestRender?.()
  }

  viewer.clock.onTick.addEventListener(onClockTick)
  motionQuery?.addEventListener?.('change', onMotionPreferenceChange)

  return {
    setRoutes,
    setMode,
    setVisible,
    destroy() {
      viewer.clock.onTick.removeEventListener(onClockTick)
      motionQuery?.removeEventListener?.('change', onMotionPreferenceChange)
      routes = []
      removePrimitive()
    },
  }
}
