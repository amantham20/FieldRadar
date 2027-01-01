// The 3D view: our robot, the robots found around it and the floor they share.
//
// Positions are metres in WPILib's field frame: x runs from the blue wall to the red one, y to
// the left and z up. Colours all come from tokens.css.

import * as THREE from '/web/vendor/three.min.js'

THREE.ColorManagement.enabled = false // colours stay the sRGB numbers CSS uses

const { PI, abs, cos, exp, hypot, max, min, round, sin, tan } = Math

const JUMP = 1.5 // metres at once, beyond which a robot is faded across rather than slid
const COAST = 0.25 // seconds to keep things moving when updates stop coming
const GHOST = 0.36 // opacity of a robot that is out of view
const VAGUE = 0.35 // metres of error before the floor shows it
const MOVING = 0.5 // m/s before a robot gets a streak
const AHEAD = 0.5 // seconds into the future that a streak reaches
const RADIUS = 0.425 // half a robot, bumpers included
const RANGE = 10 // metres within which the cameras look for robots, as in config.py
const CHANGE = 0.6 // seconds to change view
const GAP = 4 // pixels kept between plates
const RINGS = { ft: [1.524, 5], m: [2, 2] } // how far apart distance rings are, in metres and as labelled

const STYLE = `
.scene-root { position: relative; width: 100%; height: 100%; overflow: hidden; background: var(--stage); }
.scene-root canvas, .scene-plates { position: absolute; inset: 0; transition: opacity 0.3s, filter 0.3s; }
.scene-stale canvas, .scene-stale .scene-plates { opacity: 0.35; filter: grayscale(1); }
.scene-plates { pointer-events: none; font: 600 var(--size-small)/1 var(--font); font-variant-numeric: tabular-nums; }
.scene-message { position: absolute; inset: 0; width: 24em; height: max-content; margin: auto; text-align: center;
  color: var(--ink-soft); font: 500 var(--size-body)/1.4 var(--font); }
.scene-ring { position: absolute; padding: 2px 5px; background: var(--floor); color: var(--ink-soft); }
.scene-plates:not(.scene-bare) .scene-ring { display: none; }

.scene-label { position: absolute; opacity: 0; transition: opacity 0.2s; will-change: transform;
  --cloth: var(--line); --trim: var(--ink-soft); }
.scene-label.scene-shown { opacity: 1; }
.scene-red { --cloth: var(--cloth-red); --trim: var(--red); }
.scene-blue { --cloth: var(--cloth-blue); --trim: var(--blue); }
.scene-stem { position: absolute; left: -1px; bottom: 0; width: 2px; height: 1px; transform-origin: bottom; background: var(--trim); }
.scene-plate { position: absolute; bottom: 0; display: flex; gap: 7px; align-items: center; padding: 3px 8px;
  border-radius: 4px; background: var(--cloth); color: var(--cloth-ink); white-space: nowrap; cursor: pointer; }
.scene-shown .scene-plate { pointer-events: auto; }
.scene-plate b { font-size: var(--size-number); font-weight: 700; }
.scene-guess .scene-plate, .scene-unknown .scene-plate, .scene-ghost .scene-plate {
  background: var(--panel); box-shadow: inset 0 0 0 2px var(--trim); color: var(--ink); }
.scene-unknown .scene-plate b { font-size: var(--size-body); }
.scene-ghost .scene-plate { color: var(--ink-soft); }
.scene-picked .scene-plate { outline: 2px solid var(--ink); outline-offset: 2px; }
`

// Shaders

const GRAIN = `
// Noise too faint to see, which keeps slow gradients from showing as bands.
float grain() { return (fract(52.983 * fract(dot(gl_FragCoord.xy, vec2(0.06711, 0.00584)))) - 0.5) / 128.0; }`

const FLOOR_VERTEX = `
varying vec2 at;
void main() {
  vec4 world = modelMatrix * vec4(position, 1.0);
  at = world.xy;
  gl_Position = projectionMatrix * viewMatrix * world;
}`

const FLOOR = `
varying vec2 at;
uniform vec3 stage, ground, seen, line, red, blue;
uniform vec2 size;       // the field, or zero without one
uniform vec3 us;         // our x, y and heading
uniform vec4 cameras[8]; // x, y, yaw and half the field of view of each, on our robot
uniform int cameraCount;
uniform float ringGap, shown;
${GRAIN}

vec2 turn(vec2 v, float a) { return vec2(v.x * cos(a) - v.y * sin(a), v.x * sin(a) + v.y * cos(a)); }

// How much of a pixel a stripe covers, so that thin ones stay smooth far away.
float stripe(float off, float halfWidth, float pixel) {
  return clamp((halfWidth - abs(off)) / pixel + 0.5, 0.0, 1.0) * min(1.0, 2.0 * halfWidth / pixel);
}

void main() {
  vec2 pixel = max(fwidth(at), 1e-5);
  vec2 here = turn(at - us.xy, -us.z);
  float view = 0.0;
  for (int i = 0; i < cameraCount; i++) {
    vec2 p = turn(here - cameras[i].xy, -cameras[i].z);
    float inside = p.x * sin(cameras[i].w) - abs(p.y) * cos(cameras[i].w);
    view = max(view, smoothstep(0.0, 0.1, inside) * (1.0 - smoothstep(0.8, 1.0, length(p) / ${RANGE}.0)));
  }
  vec3 colour = mix(ground, seen, view);

  if (size.x > 0.0) {
    colour = mix(colour, blue, 0.24 * exp(-2.0 * max(at.x, 0.0)));
    colour = mix(colour, red, 0.24 * exp(-2.0 * max(size.x - at.x, 0.0)));
    colour = mix(colour, line, stripe(at.x - size.x / 2.0, 0.025, pixel.x));
    vec2 edge = min(at, size - at);
    vec2 inner = clamp((edge - 0.05) / pixel + 0.5, 0.0, 1.0);
    vec2 outer = clamp(edge / pixel + 0.5, 0.0, 1.0);
    colour = mix(line, colour, inner.x * inner.y);
    colour = mix(stage, colour, outer.x * outer.y);
  } else {
    float away = length(here);
    float ring = max(1.0, floor(away / ringGap + 0.5)) * ringGap;
    colour = mix(colour, line, stripe(away - ring, 0.015, fwidth(away)));
    colour = mix(colour, stage, smoothstep(8.0, 14.0, away));
  }
  gl_FragColor = vec4(mix(stage, colour, shown) + grain(), 1.0);
}`

const SOLID_VERTEX = `
attribute float paint;
uniform vec3 paints[4];
varying vec3 colour, facing, toEye;
varying float height;
void main() {
  vec4 world = modelMatrix * vec4(position, 1.0);
  colour = paints[int(paint)];
  facing = mat3(modelMatrix) * normal;
  toEye = cameraPosition - world.xyz;
  height = world.z;
  gl_Position = projectionMatrix * viewMatrix * world;
}`

// Soft light from above and a brighter lamp over the viewer's left shoulder. A surface facing
// straight up is exactly its own colour.
const SOLID = `
varying vec3 colour, facing, toEye;
varying float height;
uniform vec3 lamp;
uniform float opacity, relief;
void main() {
  vec3 n = normalize(facing);
  float lit = 0.55 + 0.15 * n.z + 0.37 * max(dot(n, lamp), 0.0);
  lit *= mix(0.72, 1.0, smoothstep(0.0, 0.22, height));
  float shine = 0.1 * pow(max(dot(n, normalize(lamp + normalize(toEye))), 0.0), 24.0);
  gl_FragColor = vec4(mix(colour, colour * lit + shine, relief), opacity);
}`

const MARK_VERTEX = `
varying vec2 at, place;
void main() {
  at = position.xy;
  vec4 world = modelMatrix * vec4(position, 1.0);
  place = world.xy;
  gl_Position = projectionMatrix * viewMatrix * world;
}`

/** A mark on the floor, cut off at the edge of the field. `at` runs from -1 to 1 across it. */
const mark = alpha => `
varying vec2 at, place;
uniform vec3 tint;
uniform vec2 size;
uniform float strength;
${GRAIN}
void main() {
  if (size.x > 0.0 && (min(place.x, place.y) < 0.0 || place.x > size.x || place.y > size.y)) discard;
  float r = length(at);
  gl_FragColor = vec4(tint, strength * (${alpha}) + grain());
}`

const SHADOW = mark('1.0 - smoothstep(0.5, 1.0, r)')
const DOUBT = mark('max(0.0, exp(-2.0 * r * r) - 0.135) / 0.865') // a bell curve, cut off at two sigma
const STREAK = mark('(1.0 - smoothstep(0.6, 1.0, abs(at.y) / (0.53 - 0.47 * at.x))) * (0.6 - 0.4 * at.x)')
const HALO = mark('clamp((0.04 - abs(r - 0.95)) / fwidth(r) + 0.5, 0.0, 1.0)')

// Shapes

const CLOTH = 0, BODY = 1, TRIM = 2, MARKING = 3 // the paints on a model

/** Points round a square with rounded corners, each with the direction that is outwards there. */
function outline(half, corner, steps = 12) {
  const points = []
  for (const [quarter, [sx, sy]] of [[1, 1], [-1, 1], [-1, -1], [1, -1]].entries()) {
    for (let i = 0; i <= steps; i++) {
      const angle = ((quarter + i / steps) * PI) / 2
      const [nx, ny] = [cos(angle), sin(angle)]
      points.push([sx * (half - corner) + corner * nx, sy * (half - corner) + corner * ny, nx, ny])
    }
  }
  return points
}

/** Rounds off the corners of a cross-section, given as [out, up, radius]. */
function rounded(corners) {
  const path = new THREE.Path()
  corners.forEach(([x, y, radius], i) => {
    if (!radius) return i ? path.lineTo(x, y) : path.moveTo(x, y)
    const towards = ([px, py]) => {
      const reach = radius / hypot(px - x, py - y)
      return [x + (px - x) * reach, y + (py - y) * reach]
    }
    path.lineTo(...towards(corners[i - 1]))
    path.quadraticCurveTo(x, y, ...towards(corners[i + 1]))
  })
  return path.getPoints(5).map(p => [p.x, p.y])
}

/** Carries a cross-section of [out, up] points round an outline, and can close it with a flat top. */
function sweep(around, section, closed = false) {
  const position = [], normal = [], index = []
  section.forEach(([out, up], i) => {
    const before = section[max(i - 1, 0)], after = section[min(i + 1, section.length - 1)]
    const run = after[0] - before[0], rise = after[1] - before[1], length = hypot(run, rise)
    around.forEach(([x, y, nx, ny], j) => {
      position.push(x + nx * out, y + ny * out, up)
      normal.push((nx * rise) / length, (ny * rise) / length, -run / length)
      if (i === 0) return
      const a = (i - 1) * around.length, b = i * around.length, next = (j + 1) % around.length
      index.push(a + j, a + next, b + next, a + j, b + next, b + j)
    })
  })
  if (closed) {
    const [out, up] = section.at(-1), first = position.length / 3
    around.forEach(([x, y, nx, ny], j) => {
      position.push(x + nx * out, y + ny * out, up)
      normal.push(0, 0, 1)
      if (j > 1) index.push(first, first + j - 1, first + j)
    })
  }
  return geometry(position, normal, index)
}

function geometry(position, normal, index) {
  const made = new THREE.BufferGeometry()
  made.setAttribute('position', new THREE.Float32BufferAttribute(position, 3))
  made.setAttribute('normal', new THREE.Float32BufferAttribute(normal, 3))
  made.setIndex(index)
  return made
}

/** Joins [geometry, paint] parts so they can be drawn in one go. */
function join(parts) {
  const position = [], normal = [], index = [], paint = []
  for (const [part, colour] of parts) {
    for (const i of part.index.array) index.push(paint.length + i)
    position.push(...part.attributes.position.array)
    normal.push(...part.attributes.normal.array)
    for (let i = 0; i < part.attributes.position.count; i++) paint.push(colour)
  }
  return geometry(position, normal, index).setAttribute('paint', new THREE.Float32BufferAttribute(paint, 1))
}

// Two foam noodles, one above the other, under tight cloth.
const BUMPER = rounded([
  [-0.09, 0.05], [0, 0.05, 0.03], [0, 0.105, 0.02], [-0.014, 0.115, 0.007], [0, 0.125, 0.02], [0, 0.18, 0.03], [-0.09, 0.18],
])

/** Round, because the cameras can't tell which way another robot faces. */
function otherRobot() {
  const centre = outline(0, 0)
  return join([
    [sweep(outline(RADIUS, RADIUS), BUMPER), CLOTH],
    [sweep(centre, [[0.36, 0.15], [0, 0.15]]), TRIM],
    [sweep(centre, rounded([[0.29, 0.15], [0.27, 0.42, 0.02], [0.25, 0.42]])), BODY],
    [sweep(centre, [[0.25, 0.41], [0.25, 0.46]]), TRIM],
    [sweep(centre, rounded([[0.25, 0.455], [0.268, 0.455, 0.01], [0.255, 0.56, 0.05], [0, 0.57]])), BODY],
  ])
}

function ourRobot() {
  const arrow = [[0.2, 0], [-0.15, 0.17], [-0.07, 0], [-0.15, -0.17]].map(p => new THREE.Vector2(...p))
  return join([
    [sweep(outline(RADIUS, 0.09), BUMPER), CLOTH],
    [sweep(outline(0.36, 0.05), [[0, 0.14], [0, 0.15]], true), TRIM],
    [sweep(outline(0.3, 0.08), rounded([[0, 0.15], [-0.01, 0.32, 0.03], [-0.04, 0.32]]), true), BODY],
    [new THREE.ShapeGeometry(new THREE.Shape(arrow)).translate(0, 0, 0.324), MARKING],
  ])
}

/**
 * The field's AprilTags: small plates with a square on the side that is read. They stand on the
 * floor whatever their real height, as plates in mid-air would hide the robots behind them.
 */
function tagPlates(tags) {
  const box = (...size) => new THREE.BoxGeometry(...size)
  return join(tags.flatMap(({ x, y, h = 0 }) => [
    [box(0.03, 0.24, 0.24).translate(-0.015, 0, 0.12), TRIM],
    [box(0.004, 0.16, 0.16).translate(0.002, 0, 0.12), MARKING],
  ].map(([part, paint]) => [part.rotateZ(h).translate(x, y, 0), paint])))
}

// Motion

const clamp = (x, low, high) => max(low, min(high, x))
const wrap = angle => angle - 2 * PI * round(angle / (2 * PI))
const soften = (dt, seconds) => 1 - exp(-dt / seconds)

/**
 * Turns 20 samples a second of a value and its rate into smooth motion. The goal moves on at the
 * sampled rate, and the gap between it and what is shown closes like a critically damped spring:
 * steady motion shows without lag, and corrections without a jolt.
 */
class Follower {
  constructor(stiffness) {
    Object.assign(this, { stiffness, goal: 0, rate: 0, gap: 0, gapRate: 0 })
  }

  get value() {
    return this.goal + this.gap
  }

  jump(goal) {
    Object.assign(this, { goal, rate: 0, gap: 0, gapRate: 0 })
  }

  /** Takes a new sample. What is shown stays where it is, and carries on just as fast. */
  aim(goal, rate) {
    this.gap += this.goal - goal
    this.gapRate += this.rate - rate
    this.goal = goal
    this.rate = rate
  }

  step(dt, coast) {
    const pull = this.gapRate + this.stiffness * this.gap
    const left = exp(-this.stiffness * dt)
    this.goal += this.rate * coast
    this.gap = (this.gap + pull * dt) * left
    this.gapRate = (this.gapRate - this.stiffness * pull * dt) * left
  }
}

/**
 * How far back a camera tilted down by `pitch` must be for some points to fit in a box on screen,
 * and where the spot it looks at then lands. Points are [ahead, left] of that spot.
 */
function fit(points, pitch, focal, box) {
  const bounds = distance => {
    const scales = points.map(([ahead]) => focal / max(distance + ahead * cos(pitch), 0.01))
    const across = points.map(([, left], i) => -left * scales[i])
    const down = points.map(([ahead], i) => -ahead * sin(pitch) * scales[i])
    return { left: min(...across), right: max(...across), top: min(...down), bottom: max(...down) }
  }
  let near = 1, far = 200
  for (let i = 0; i < 30; i++) {
    const middle = (near + far) / 2, b = bounds(middle)
    if (b.right - b.left < box.right - box.left && b.bottom - b.top < box.bottom - box.top) far = middle
    else near = middle
  }
  const b = bounds(far)
  return { pitch, distance: far, x: (box.left + box.right - b.left - b.right) / 2, y: box.bottom - b.bottom }
}

/** What a robot's plate says, and how sure we are of it. */
function caption({ team, how, text }) {
  if (team != null) return how === 'read' || how === 'elimination' ? [`${team}`, 'firm'] : [`${team}?`, 'guess']
  return [/^\d{1,5}$/.test(text) ? `${text}?` : '?', 'unknown'] // longer is two readings run together
}

function say(element, text) {
  if (element.textContent !== text) element.textContent = text
}

function add(tag, className, parent) {
  const made = document.createElement(tag)
  made.className = className
  parent.append(made)
  return made
}

export function createScene(container, { onSelect } = {}) {
  const root = add('div', 'scene-root', container)
  add('style', '', root).textContent = STYLE

  let renderer
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true })
  } catch {
    add('p', 'scene-message', root).textContent =
      "This browser can't draw the 3D view. Turn on hardware acceleration in its settings, then reload the page."
    const methods = ['setField', 'update', 'setView', 'setTheme', 'setStale', 'select']
    return Object.fromEntries(methods.map(name => [name, () => {}]))
  }
  const plates = add('div', 'scene-plates', root)

  const scene = new THREE.Scene()
  const camera = new THREE.PerspectiveCamera(30, 1, 1, 300)
  camera.up.set(0, 0, 1)

  const colours = {}
  for (const name of ['stage', 'floor', 'seen', 'line', 'body', 'ink', 'red', 'blue']) colours[name] = new THREE.Color()
  const lamp = { value: new THREE.Vector3() }
  const size = { value: new THREE.Vector2() }
  let shade = 0 // how dark the shadows under robots are

  // Things to draw

  function put(shape, material, order) {
    const mesh = new THREE.Mesh(shape, material)
    mesh.renderOrder = order
    scene.add(mesh)
    return mesh
  }

  const solid = (paints, relief, options) => new THREE.ShaderMaterial({
    uniforms: { paints: { value: paints }, relief: { value: relief }, opacity: { value: 1 }, lamp },
    vertexShader: SOLID_VERTEX,
    fragmentShader: SOLID,
    ...options,
  })

  const floor = {
    stage: { value: colours.stage },
    ground: { value: colours.floor },
    seen: { value: colours.seen },
    line: { value: colours.line },
    red: { value: colours.red },
    blue: { value: colours.blue },
    size,
    us: { value: new THREE.Vector3() },
    cameras: { value: Array.from({ length: 8 }, () => new THREE.Vector4()) },
    cameraCount: { value: 0 },
    ringGap: { value: 1 },
    shown: { value: 0 },
  }
  // Nothing is ever below the floor, so it needs no depth and marks on it can't flicker.
  const ground = put(new THREE.PlaneGeometry(), new THREE.ShaderMaterial({
    uniforms: floor, vertexShader: FLOOR_VERTEX, fragmentShader: FLOOR, depthTest: false, depthWrite: false,
  }), -1)
  const tags = put(new THREE.BufferGeometry(), solid([colours.line, colours.line, colours.line, colours.stage], 0.4), 0)

  const square = new THREE.PlaneGeometry(2, 2)
  const addMark = (fragmentShader, order) => put(square, new THREE.ShaderMaterial({
    uniforms: { tint: { value: colours.ink }, strength: { value: 0 }, size },
    vertexShader: MARK_VERTEX,
    fragmentShader,
    transparent: true,
    depthWrite: false,
  }), order)

  function setMark(mesh, strength, x, y, angle, long, short) {
    mesh.visible = strength > 0
    mesh.material.uniforms.strength.value = strength
    mesh.position.set(x, y, 0)
    mesh.rotation.z = angle
    mesh.scale.set(long, short, 1)
  }

  const depthOnly = solid([colours.line, colours.line, colours.line, colours.line], 0, { colorWrite: false })

  /** A robot's model and shadow. */
  class Body {
    constructor(shape) {
      this.paint = solid([colours.line, colours.body, colours.line, colours.ink], 1)
      this.model = put(shape, this.paint, 11)
      this.front = put(shape, depthOnly, 10) // drawn first, stops a faded robot's insides showing
      this.shadow = addMark(SHADOW, 1)
      this.shadow.material.uniforms.tint.value = new THREE.Color(0)
    }

    place(x, y, heading, opacity) {
      this.model.position.set(x, y, 0)
      this.model.rotation.z = heading
      this.front.position.copy(this.model.position)
      this.front.rotation.z = heading
      this.model.visible = opacity > 0
      this.front.visible = opacity > 0 && opacity < 1
      this.paint.transparent = opacity < 1
      this.paint.uniforms.opacity.value = opacity
      setMark(this.shadow, shade * opacity, x, y, 0, 0.66, 0.66)
    }

    wear(alliance) {
      this.paint.uniforms.paints.value[CLOTH] = colours[alliance] ?? colours.line
    }
  }

  /** A robot the cameras have found: its model, its marks on the floor and its plate. */
  class Robot {
    x = new Follower(9)
    y = new Follower(9)
    body = new Body(shapes.other)
    doubt = addMark(DOUBT, 2)
    streak = addMark(STREAK, 3)
    halo = addMark(HALO, 4)
    label = add('div', 'scene-label', plates)
    stem = add('div', 'scene-stem', this.label)
    plate = add('div', 'scene-plate', this.label)
    name = add('b', '', this.plate)
    age = add('span', '', this.plate)
    half = 0 // the plate's size in pixels, once it has been laid out
    tall = 0

    constructor() {
      this.plate.robot = this
      sizes.observe(this.plate)
    }

    appear({ id, x, y }) {
      this.x.jump(x)
      this.y.jump(y)
      Object.assign(this, { id, error: null, leaving: false, shown: false, opacity: 0, vx: 0, vy: 0, lift: 0 })
    }

    tell({ x, y, vx = 0, vy = 0, error, alliance, live = true, age = 0, ...identity }, late) {
      this.x.aim(x + vx * late, vx)
      this.y.aim(y + vy * late, vy)
      this.live = live
      const [long = 0, short = long, angle = 0] = error ?? []
      if (!this.error) Object.assign(this, { long, short, angle })
      this.error = { long, short, angle }

      this.body.wear(alliance)
      this.doubt.material.uniforms.tint.value = this.streak.material.uniforms.tint.value = colours[alliance] ?? colours.line
      const [name, sureness] = caption(identity)
      this.look = `scene-label scene-${alliance} scene-${sureness}${live ? '' : ' scene-ghost'}`
      say(this.name, name)
      say(this.age, live ? '' : `${max(1, round(age))} s ago`)
      this.age.hidden = live
      this.dress()
    }

    dress() {
      const look = this.look + (this.shown ? ' scene-shown' : '') + (this.id === picked ? ' scene-picked' : '')
      if (this.label.className !== look) this.label.className = look
    }

    move(dt, coast) {
      this.x.step(dt, coast)
      this.y.step(dt, coast)
      const x = this.x.value, y = this.y.value
      const goal = this.leaving ? 0 : this.live ? 1 : GHOST
      this.opacity += clamp(goal - this.opacity, -4 * dt, 4 * dt)
      this.body.place(x, y, 0, this.opacity)
      setMark(this.halo, this.id === picked ? this.opacity : 0, x, y, 0, 0.64, 0.64)

      // Error and speed jitter from one camera frame to the next.
      const k = soften(dt, 0.2)
      this.long += (this.error.long - this.long) * k
      this.short += (this.error.short - this.short) * k
      this.angle += (this.error.angle - this.angle - PI * round((this.error.angle - this.angle) / PI)) * k
      const vague = clamp((this.long - VAGUE) / 0.25, 0, 1) * min(1, 1 / this.long)
      const fits = min(2, 3 / this.long) // two sigma, but never enough to flood the field
      setMark(this.doubt, 0.4 * vague * this.opacity, x, y, this.angle, fits * this.long, fits * this.short)

      this.vx += (this.x.rate - this.vx) * k
      this.vy += (this.y.rate - this.vy) * k
      const speed = hypot(this.vx, this.vy)
      const reach = (RADIUS + speed * AHEAD) / 2 // the streak ends where the bumper will be
      const moving = this.live ? clamp((speed - MOVING) / 0.4, 0, 1) : 0
      const along = moving ? reach / speed : 0
      setMark(this.streak, 0.75 * moving * this.opacity, x + this.vx * along, y + this.vy * along, Math.atan2(this.vy, this.vx), reach, 0.28)
    }
  }

  // State

  const shapes = { ours: ourRobot(), other: otherRobot() }
  const ours = { x: new Follower(16), y: new Follower(16), h: new Follower(16), body: new Body(shapes.ours), told: null }
  const robots = [] // those on screen, including any fading out
  const spare = [] // those no longer needed, kept for the next to appear
  const calm = matchMedia('(prefers-reduced-motion: reduce)')
  let field = null
  let located = null // whether positions are on the field, or only relative to us
  let alliance = null
  let picked = null // id of the selected robot
  let stale = false
  let sinceUpdate = 0
  let usualDelay = Infinity

  // Camera

  let width = 0, height = 0, focal = 1
  let rigs = {}
  let view = 'follow'
  let change = 0 // 0 in the follow view, 1 in the field view
  let yaw = 0
  let turn = 0

  function resize() {
    width = root.clientWidth
    height = root.clientHeight
    if (!width || !height) return
    renderer.setPixelRatio(min(devicePixelRatio, 1.5))
    renderer.setSize(width, height)
    camera.aspect = width / height
    focal = height / 2 / tan((camera.fov * PI) / 360)
    // What the page's panels leave free, less some room for the plates above distant robots.
    const box = width > 700
      ? { left: 100, right: width - 264, top: 56, bottom: height - 72 }
      : { left: 8, right: width - 8, top: 150, bottom: height - 276 }
    box.bottom = max(box.bottom, box.top + 60)
    const corners = (ahead, behind, side, farSide = side) => [[-behind, side], [-behind, -side], [ahead, farSide], [ahead, -farSide]]
    rigs = {
      follow: fit(corners(8, 2.3, 1.4, 2.6), 0.6, focal, box),
      around: fit(corners(9, 7, 7), 0.75, focal, box),
      field: field && fit(corners(field.length / 2, field.length / 2, field.width / 2), 0.62, focal, box),
    }
    draw(0)
  }

  function placeCamera(dt) {
    change = clamp(change + (view === 'field' ? dt : -dt) / CHANGE, 0, 1)
    const k = change * change * (3 - 2 * change)
    const mix = (a, b) => a + (b - a) * k
    const from = rigs.follow, to = located ? rigs.field : rigs.around

    yaw += wrap(ours.h.value - yaw) * soften(dt, 0.1)
    const end = !located ? yaw : alliance === 'red' ? PI : 0
    // The short way round, but without changing its mind on the way.
    turn = k > 0 && k < 1 ? turn + wrap(end - yaw - turn) : wrap(end - yaw)
    const heading = yaw + turn * k, c = cos(heading), s = sin(heading)

    const x = mix(ours.x.value, located ? field.length / 2 : 0)
    const y = mix(ours.y.value, located ? field.width / 2 : 0)
    const pitch = mix(from.pitch, to.pitch), distance = mix(from.distance, to.distance)
    camera.position.set(x - distance * cos(pitch) * c, y - distance * cos(pitch) * s, distance * sin(pitch))
    camera.lookAt(x, y, 0)
    camera.setViewOffset(width, height, width / 2 - mix(from.x, to.x), height / 2 - mix(from.y, to.y), width, height)
    camera.updateMatrixWorld()
    lamp.value.set(-0.35 * c - 0.45 * s, 0.45 * c - 0.35 * s, 0.82)
  }

  const spot = new THREE.Vector3()

  /** Finds a place on screen: sets `spot` to pixels across and down, and metres from the camera. */
  function find(x, y, z) {
    const away = -spot.set(x, y, z).applyMatrix4(camera.matrixWorldInverse).z
    spot.applyMatrix4(camera.projectionMatrix)
    return spot.set(((1 + spot.x) / 2) * width, ((1 - spot.y) / 2) * height, away)
  }

  // Plates

  const rings = [1, 2, 3, 4].map(() => add('div', 'scene-ring', plates))
  const stack = [] // robots whose plates show, nearest first

  function locate(robot) {
    find(robot.x.value, robot.y.value, 0.25)
    robot.bodyX = spot.x
    robot.bodyY = spot.y
    robot.radius = (RADIUS * focal) / spot.z
    const onScreen = spot.z > 1 && spot.x > 0 && spot.x < width && spot.y > 0 && spot.y < height
    find(robot.x.value, robot.y.value, 0.8)
    robot.brow = spot.y // clear of the far edge of its top
    find(robot.x.value, robot.y.value, 0.57)
    robot.across = spot.x
    robot.top = spot.y
    const shown = onScreen && !robot.leaving
    if (shown === robot.shown) return
    robot.shown = shown
    robot.dress()
    if (shown) stack.push(robot)
    else stack.splice(stack.indexOf(robot), 1)
  }

  const rank = robot => (robot.id === picked ? Infinity : robot.top)

  const overlap = (a, b) => abs(a.middle - b.middle) < a.half + b.half + GAP &&
    a.bottom > b.bottom - b.tall - GAP && a.bottom - a.tall < b.bottom + GAP

  /** Moves a robot's plate up, or down, until it is clear of part of the stack. */
  function clear(robot, from, to, down) {
    for (let tries = from; tries < to; tries++) {
      for (let i = from; i < to; i++) {
        const other = stack[i]
        if (overlap(robot, other)) robot.bottom = down ? other.bottom + robot.tall + GAP : other.bottom - other.tall - GAP
      }
    }
  }

  /** Where plates would overlap, the nearest robot's stays put and the others rise above it. */
  function arrangePlates(dt) {
    for (const robot of robots) locate(robot)
    // A robot must be clearly nearer to change places, or two side by side would keep swapping.
    for (let i = 1; i < stack.length; i++) {
      for (let j = i; j > 0 && rank(stack[j]) > rank(stack[j - 1]) + 8; j--) {
        const robot = stack[j]
        stack[j] = stack[j - 1]
        stack[j - 1] = robot
      }
    }
    for (let i = 0; i < stack.length; i++) {
      const robot = stack[i]
      robot.middle = clamp(robot.across, robot.half + GAP, width - robot.half - GAP)
      robot.bottom = robot.brow
      clear(robot, 0, i, false)
    }
    // Any pushed off the top of the screen come back down, moving the ones below out of their way.
    for (let i = stack.length - 1; i >= 0; i--) {
      const robot = stack[i]
      robot.bottom = max(robot.bottom, robot.tall + GAP)
      clear(robot, i + 1, stack.length, true)
      const lift = robot.top - robot.bottom
      robot.lift += (lift - robot.lift) * (robot.lift ? soften(dt, 0.08) : 1)
      const x = round(robot.across), rise = round(robot.lift)
      robot.label.style.transform = `translate(${x}px, ${round(robot.top)}px)`
      robot.plate.style.transform = `translate(${round(robot.middle - robot.half) - x}px, ${-rise}px)`
      robot.stem.style.transform = `scaleY(${max(rise, 0)})`
      robot.label.style.zIndex = stack.length - i
    }
  }

  // Drawing

  function draw(dt) {
    if (!width || !height || located === null) return
    const moving = stale ? 0 : dt
    const coast = sinceUpdate < COAST ? moving : 0
    sinceUpdate += moving
    floor.shown.value = min(1, floor.shown.value + dt / 0.4)

    for (const axis of [ours.x, ours.y, ours.h]) axis.step(moving, coast)
    ours.body.place(ours.x.value, ours.y.value, ours.h.value, 1)
    floor.us.value.set(ours.x.value, ours.y.value, ours.h.value)
    placeCamera(dt)

    for (let i = robots.length - 1; i >= 0; i--) {
      robots[i].move(moving, coast)
      if (robots[i].leaving && robots[i].opacity <= 0 && !robots[i].shown) spare.push(...robots.splice(i, 1))
    }
    arrangePlates(dt)
    if (!located) {
      rings.forEach((ring, i) => {
        const away = floor.ringGap.value * (i + 1)
        find(away * cos(-0.9), away * sin(-0.9), 0)
        ring.style.transform = `translate(${round(spot.x)}px, ${round(spot.y)}px) translate(-50%, -50%)`
      })
    }
    renderer.render(scene, camera)
  }

  let last = 0
  function frame(time) {
    requestAnimationFrame(frame)
    const dt = min((time - last) / 1000, 0.1)
    last = time
    const settled = change === (view === 'field' ? 1 : 0)
    const hidden = document.body.dataset.tab === 'prematch'
    if (!hidden && (!stale || !settled)) draw(dt)
  }

  // For the page

  /** Seconds a snapshot was held up on its way here, compared with a usual one. */
  function lateness(t) {
    const delay = performance.now() / 1000 - t
    usualDelay = delay < usualDelay || delay > usualDelay + 1 ? delay : usualDelay + (delay - usualDelay) * 0.01
    return min(COAST, delay - usualDelay) || 0
  }

  function layFloor(onField) {
    located = onField
    size.value.set(onField ? field.length : 0, onField ? field.width : 0)
    ground.position.set(size.value.x / 2, size.value.y / 2, 0)
    ground.scale.set(onField ? field.length + 1 : 30, onField ? field.width + 1 : 30, 1)
    ground.visible = true
    tags.visible = onField
    plates.classList.toggle('scene-bare', !onField)
  }

  function setField(next) {
    field = next?.length > 0 && next.width > 0 ? next : null
    const views = (next?.cameras ?? []).slice(0, 8)
    views.forEach((c, i) => floor.cameras.value[i].set(c.x, c.y, c.yaw, c.half))
    floor.cameraCount.value = views.length
    tags.geometry.dispose()
    tags.geometry = tagPlates(next?.tags ?? [])
    if (located !== null) layFloor(located && field !== null)
    resize()
  }

  function followUs({ t, x, y, h }, late) {
    const { told } = ours
    const gap = told ? t - told.t : 0
    if (gap > 0 && gap < 0.5 && hypot(x - ours.x.value, y - ours.y.value) < JUMP) {
      // Halfway to the newest speed, as our position doesn't always change between snapshots.
      const vx = (ours.x.rate + (x - told.x) / gap) / 2
      const vy = (ours.y.rate + (y - told.y) / gap) / 2
      const spin = (ours.h.rate + wrap(h - told.h) / gap) / 2
      const near = ours.h.value + wrap(h - ours.h.value)
      ours.x.aim(x + vx * late, vx)
      ours.y.aim(y + vy * late, vy)
      ours.h.aim(near + spin * late, spin)
    } else if (gap !== 0 || !told) {
      ours.x.jump(x)
      ours.y.jump(y)
      ours.h.jump(h)
      yaw = h
    }
    ours.told = { t, x, y, h }
  }

  function update(snapshot) {
    if (!snapshot || document.hidden) return
    const late = lateness(snapshot.t)
    const onField = field !== null && (snapshot.pose?.source ?? 'none') !== 'none'
    if (onField !== located) {
      // Positions now mean something else, so start afresh.
      layFloor(onField)
      floor.shown.value = 0
      ours.told = null
      for (const robot of robots) Object.assign(robot, { leaving: true, opacity: 0 })
    }
    const { x = 0, y = 0, h = 0 } = onField ? snapshot.pose : {}
    followUs({ t: snapshot.t, x, y, h }, late)
    alliance = snapshot.alliance
    ours.body.wear(alliance)
    const unit = snapshot.units === 'm' ? 'm' : 'ft'
    floor.ringGap.value = RINGS[unit][0]
    rings.forEach((ring, i) => say(ring, `${RINGS[unit][1] * (i + 1)} ${unit}`))

    const told = (snapshot.robots ?? []).filter(r => Number.isFinite(r.x) && Number.isFinite(r.y))
    for (const robot of robots) {
      const now = told.find(r => r.id === robot.id)
      if (!now || hypot(now.x - robot.x.value, now.y - robot.y.value) > JUMP) robot.leaving = true
    }
    for (const now of told) {
      let robot = robots.find(r => r.id === now.id && !r.leaving)
      if (!robot) {
        robot = spare.pop() ?? new Robot()
        robot.appear(now)
        robots.push(robot)
      }
      robot.tell(now, late)
    }
    sinceUpdate = 0
  }

  function setView(next) {
    view = next
    if (calm.matches || located === null) change = view === 'field' ? 1 : 0
  }

  function setTheme() {
    const probe = add('i', '', root)
    for (const [name, colour] of Object.entries(colours)) {
      probe.style.color = `var(--${name})`
      colour.setStyle(getComputedStyle(probe).color)
    }
    probe.remove()
    renderer.setClearColor(colours.stage)
    shade = colours.stage.g > 0.5 ? 0.22 : 0.55
    draw(0)
  }

  function setStale(isStale) {
    stale = isStale
    root.classList.toggle('scene-stale', stale)
  }

  function select(id) {
    picked = id ?? null
    for (const robot of robots) robot.dress()
    draw(0)
  }

  /** The robot whose plate or body is under the pointer. */
  function under({ target, clientX, clientY }) {
    const plate = target.closest('.scene-plate')
    if (plate) return plate.robot
    const { left, top } = root.getBoundingClientRect()
    let best = null, nearest = 1.1
    for (const robot of stack) {
      const off = hypot(robot.bodyX - clientX + left, robot.bodyY - clientY + top) / max(robot.radius, 22)
      if (off < nearest) [best, nearest] = [robot, off]
    }
    return best
  }

  root.addEventListener('click', event => {
    const id = under(event)?.id ?? null
    select(id)
    onSelect?.(id)
  })
  root.addEventListener('pointermove', event => { root.style.cursor = under(event) ? 'pointer' : '' })

  const sizes = new ResizeObserver(entries => {
    for (const { target } of entries) {
      if (target === root) {
        resize()
        continue
      }
      const { robot } = target
      if (!robot.tall) robot.lift = 0 // was placed without knowing its size, so don't ease from there
      robot.half = target.offsetWidth / 2
      robot.tall = target.offsetHeight
    }
  })

  // Drawing one of everything now builds the shaders, so nothing stutters when it first appears.
  spare.push(new Robot())
  renderer.render(scene, camera)
  for (const mesh of scene.children) mesh.visible = false
  root.prepend(renderer.domElement)

  setTheme()
  resize()
  sizes.observe(root)
  requestAnimationFrame(frame)
  return { setField, update, setView, setTheme, setStale, select }
}
