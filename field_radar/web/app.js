// The panels around the 3D view. The 3D view gets every snapshot; the panels repaint five times a
// second, about as fast as a changing number can be read.

import { matchName, openPrematch } from '/web/prematch.js'

const REPAINT = 200
const SILENCE = 1000 // ms without data before positions count as old
const GIVE_UP = 2500 // ms before a silent connection is replaced
const LONGEST_WAIT = 2000 // ms between attempts to reconnect
const HOLD = 600 // ms a robot keeps its name after the service becomes less sure of it
const FORGET = 180_000 // ms, longer than a match: anything older was seen in an earlier one
const LIST_ROWS = 9 // as many as fit above the Driver Station
const FEET = 3.28084
const SURENESS = { read: 2, elimination: 2, guess: 1 }
const DIRECTIONS = ['Ahead', 'Ahead left', 'Left', 'Behind left', 'Behind', 'Behind right', 'Right', 'Ahead right']

const $ = selector => document.querySelector(selector)
const $$ = selector => [...document.querySelectorAll(selector)]
const wrap = (x, turn) => x - turn * Math.round(x / turn) // to between -turn/2 and turn/2

/** Touches the page only when something has changed. */
function put(target, key, value) {
  if (target[key] !== value) target[key] = value
}

let field = null
let snapshot = null
let robots = [] // what the panels know about each robot in the snapshot, those in view first
let live = false
let heard = -Infinity // when the last snapshot came
const lastSeen = new Map() // team -> when

// 3D view. The panels must work without it, so any call may fail.

let scene = null
let sceneFailed = false
let view = 'follow'

function tell(method, ...args) {
  try {
    scene?.[method](...args)
  } catch (error) {
    console.error(error)
  }
}

import('/web/scene.js').then(({ createScene }) => {
  scene = createScene($('#scene'), { onSelect: id => choose(id === null ? null : { id }) })
  if (field) tell('setField', field)
  tell('setView', view)
  tell('setStale', !live)
  if (snapshot) tell('update', snapshot)
  tell('select', shownChoice)
}).catch(error => {
  console.error(error)
  sceneFailed = true
})

// Connection

let socket = null
let stirred = 0 // when the connection last did anything
let wait = 250
let redial = 0

function connect() {
  clearTimeout(redial)
  if (socket) {
    socket.onmessage = socket.onclose = null
    socket.close()
  }
  stirred = performance.now()
  socket = new WebSocket(new URL('/live', location.href.replace(/^http/, 'ws')))
  socket.onmessage = event => {
    stirred = performance.now()
    wait = 250
    socket.send('') // tells the robot it has arrived, so that updates never queue up
    receive(JSON.parse(event.data))
  }
  socket.onclose = () => {
    stirred = performance.now()
    heard = -Infinity
    redial = setTimeout(connect, wait)
    wait = Math.min(2 * wait, LONGEST_WAIT)
    tick()
  }
}

function receive(message) {
  if (message.field) {
    field = message.field
    tell('setField', field)
    return
  }
  heard = performance.now()
  snapshot = message
  robots = track(snapshot, heard)
  tell('update', snapshot)
  followChoice()
  if (!live) tick()
}

function tick() {
  const now = performance.now()
  if (now - stirred > GIVE_UP) connect()
  const fresh = now - heard < SILENCE
  if (fresh !== live) {
    live = fresh
    tell('setStale', !live)
    document.body.dataset.link = live ? 'live' : 'lost'
  }
  if (snapshot) paint(now)
}

// Robots

/** Works out where each robot is from where we are, steadying what would otherwise flicker. */
function track({ robots: found, pose }, now) {
  const named = new Set(found.map(r => r.team))
  return found.map(r => {
    const robot = robots.find(known => known.id === r.id) ?? {}

    // The service's certainty wavers around its limits, so the last name stands for a moment
    // unless something contradicts it. Changed in the snapshot too, so the 3D view agrees.
    const sure = SURENESS[r.how] ?? 0
    const contradicted = r.team ? r.team !== robot.team : named.has(robot.team)
    if (sure < robot.sure && !contradicted && now - robot.namedAt < HOLD) {
      r.team = robot.team
      r.how = robot.how
      r.alliance ??= robot.side // a black and white camera's colour came with the name
    } else {
      Object.assign(robot, { team: r.team, how: r.how, sure, namedAt: now })
    }

    const x = r.x - pose.x
    const y = r.y - pose.y
    const distance = Math.hypot(x, y)
    robot.distance = robot.id ? robot.distance + 0.3 * (distance - robot.distance) : distance
    robot.bearing = Math.atan2(y, x) - pose.h
    robot.seenAt = now - r.age * 1000
    if (r.team) lastSeen.set(r.team, Math.max(robot.seenAt, lastSeen.get(r.team) ?? 0))
    return Object.assign(robot, { id: r.id, side: r.alliance, text: r.text, live: r.live })
  }).sort((a, b) => b.live - a.live)
}

// What is shown only moves once the value is clearly past it, or it would flip back and forth.

function distanceOf(robot) {
  const value = robot.distance * (snapshot.units === 'm' ? 1 : FEET)
  const step = robot.shown >= 10 ? 1 : 0.1
  if (!(Math.abs(value - robot.shown) < 0.65 * step)) {
    robot.shown = value < 9.95 ? Math.round(value * 10) / 10 : Math.round(value)
  }
  return robot.shown < 10 ? robot.shown.toFixed(1) : `${robot.shown}`
}

function directionOf(robot) {
  const eighths = robot.bearing / (Math.PI / 4) // anticlockwise from straight ahead
  if (!(Math.abs(wrap(eighths - robot.eighth, 8)) < 0.6)) robot.eighth = Math.round(eighths) & 7
  return DIRECTIONS[robot.eighth]
}

// Painting

/** The parts shared by a row and the large figure. */
function partsOf(box) {
  const [plate, number, note, words] = ['.plate', '.number', '.note', '.words'].map(part => box.querySelector(part))
  return { box, plate, number, note, words }
}

function fill(parts, { side, look, plate, number = '', note, words = '' }) {
  put(parts.box.dataset, 'side', side)
  put(parts.box.dataset, 'look', look)
  put(parts.plate, 'textContent', `${plate}`)
  put(parts.number, 'textContent', number)
  put(parts.note, 'textContent', note)
  put(parts.words, 'textContent', words)
}

/** A robot in view. Its plate says the same as in the 3D view. */
function describe(robot) {
  const { side, team, text, sure } = robot
  const reading = /^\d{1,5}$/.test(text) ? text : '' // longer is two readings run together
  return {
    side,
    look: sure === 2 ? 'sure' : 'unsure',
    plate: sure === 2 ? team : `${team ?? reading}?`,
    number: distanceOf(robot),
    note: snapshot.units,
    words: directionOf(robot),
  }
}

function paint(now) {
  paintNearest()
  listTeams()
  paintTeams(now)
  paintUnknown(now)
  paintStrip()
}

const nearest = partsOf($('#nearest'))
let nearestId = null

function paintNearest() {
  const { alliance, status } = snapshot
  const others = live ? robots.filter(r => r.live && (!alliance || (r.side && r.side !== alliance))) : []
  others.sort((a, b) => a.distance - b.distance)
  // Two robots about as far away as each other would keep swapping places.
  const held = others.find(r => r.id === nearestId)
  const robot = held?.distance < others[0]?.distance + 0.3 ? held : others[0]
  nearestId = robot?.id

  put($('#nearest'), 'hidden', !robot)
  put($('#notice'), 'hidden', !!robot)
  if (robot) {
    fill(nearest, describe(robot))
    put($('#nearest h2'), 'textContent', alliance ? 'Nearest opponent' : 'Nearest robot')
  } else {
    put($('#notice'), 'textContent', !live ? 'Connection lost. Reconnecting.'
      : !status.fps ? 'No camera data' // not the same as nobody being there
      : alliance ? 'No opponents in view' : 'No robots in view')
  }
}

const teamRows = new Map() // team -> row
const unknownRows = new Map() // robot id -> row
let listed = ''

function makeRow(list, target) {
  const box = $('#row').content.firstElementChild.cloneNode(true)
  const row = { ...partsOf(box), button: box.querySelector('button'), arrow: box.querySelector('.arrow'), angle: 0 }
  row.button.onclick = () => choose(row.button.ariaPressed === 'true' ? null : { ...target })
  list.append(box)
  return row
}

function fillRow(row, robot, { id, team, side }, seenAt, now) {
  if (live && robot?.live) {
    fill(row, describe(robot))
    row.angle += wrap(-robot.bearing * 180 / Math.PI - row.angle, 360) // the short way round
    put(row.arrow.style, 'rotate', `${Math.round(row.angle)}deg`)
  } else {
    const seconds = Math.max(1, Math.round((now - seenAt) / 1000))
    fill(row, { side, look: 'away', plate: team ?? '?', note: now - seenAt < FORGET ? `${seconds} s ago` : 'Not seen' })
  }
  const picked = chosen && (chosen.team ? chosen.team === team : chosen.id === id)
  put(row.button, 'ariaPressed', `${!!picked}`)
}

/** Lists the match's teams, our alliance first. */
function listTeams() {
  const { roster, alliance, team: us } = snapshot
  const key = JSON.stringify([roster, alliance])
  if (key === listed) return
  listed = key
  teamRows.clear()
  const ours = alliance ?? (roster.blue.includes(us) ? 'blue' : 'red')
  const sides = ours === 'blue' ? ['blue', 'red'] : ['red', 'blue']
  $$('.group').forEach((group, i) => {
    const [title, list] = group.children
    const side = sides[i]
    group.hidden = !roster[side].length
    title.textContent = alliance ? ['Our alliance', 'Opponents'][i] : { red: 'Red alliance', blue: 'Blue alliance' }[side]
    list.replaceChildren()
    for (const team of roster[side]) teamRows.set(team, { side, ...makeRow(list, { team }) })
  })
  $('#invite').hidden = teamRows.size > 0
  $('#teams').hidden = false
}

function paintTeams(now) {
  for (const [team, row] of teamRows) {
    if (team === snapshot.team) {
      row.button.disabled = true
      fill(row, { side: row.side, look: live ? 'sure' : 'away', plate: team, note: 'Us' })
    } else {
      fillRow(row, robots.find(r => r.team === team), { team, side: row.side }, lastSeen.get(team), now)
    }
  }
}

function paintUnknown(now) {
  const unknown = robots.filter(r => !teamRows.has(r.team))
  const shown = unknown.slice(0, Math.max(1, Math.min(6, LIST_ROWS - teamRows.size)))
  for (const [id, row] of unknownRows) {
    if (shown.some(r => r.id === id)) continue
    row.box.remove()
    unknownRows.delete(id)
  }
  for (const robot of shown) {
    const { id } = robot
    if (!unknownRows.has(id)) unknownRows.set(id, makeRow($('#unknown ul'), { id }))
    fillRow(unknownRows.get(id), robot, robot, robot.seenAt, now)
  }
  put($('#unknown'), 'hidden', !unknown.length)
  put($('#unknown h2'), 'textContent', unknown.length > shown.length ? `${unknown.length} not identified` : 'Not identified')
}

function paintStrip() {
  const { match, status } = snapshot
  put($('#match'), 'textContent', matchName(match) || 'No match')
  put($('#health'), 'textContent', live && status.fps ? `${status.fps} fps, ${status.latency} ms delay` : '')
  put($('footer [data-open]'), 'disabled', false)

  const problems = [...status.problems]
  if (sceneFailed) problems.push('The 3D view could not start. Reload the page')
  put($('#problem'), 'hidden', !problems.length)
  put($('#problem span'), 'textContent', problems[0] ?? '')
  put($('#problem b'), 'textContent', problems.length > 1 ? `${problems.length - 1} more` : '')
  if (!problems.length && $('#problems:popover-open')) $('#problems').hidePopover()
  const list = $('#problems ol')
  if (problems.join('\n') === [...list.children].map(item => item.textContent).join('\n')) return
  list.replaceChildren(...problems.map(problem => Object.assign(document.createElement('li'), { textContent: problem })))
}

// Selection

let chosen = null // { id } or { team }, or null
let shownChoice = null // the robot id the 3D view was last told

function choose(target) {
  chosen = target
  followChoice()
  tick()
}

/** The service gives a robot a new id each time it is lost and found, so a choice follows the team. */
function followChoice() {
  const robot = chosen && robots.find(r => (chosen.team ? r.team === chosen.team : r.id === chosen.id))
  if (robot?.team) chosen.team = robot.team
  const id = robot?.id ?? null
  if (id === shownChoice) return
  shownChoice = id
  tell('select', id)
}

// Controls

const viewInAddress = () => (location.hash === '#prematch' ? 'prematch' : view)

function setView(name) {
  const prematch = name === 'prematch'
  document.body.dataset.tab = prematch ? 'prematch' : 'live'
  openPrematch(prematch)
  for (const button of $$('[data-view]')) button.ariaPressed = `${button.dataset.view === name}`
  if (viewInAddress() === 'prematch' !== prematch) {
    history.replaceState(null, '', prematch ? '#prematch' : location.pathname + location.search)
  }
  if (prematch) return // the 3D view keeps the camera it had
  view = name
  tell('setView', name)
}

addEventListener('hashchange', () => setView(viewInAddress()))

function setTheme(name) {
  document.documentElement.dataset.theme = name
  for (const button of $$('[data-colours]')) button.ariaPressed = `${button.dataset.colours === name}`
  try {
    localStorage.theme = name
  } catch {} // storage can be turned off
  tell('setTheme')
}

for (const button of $$('[data-view]')) button.onclick = () => setView(button.dataset.view)
for (const button of $$('[data-colours]')) button.onclick = () => setTheme(button.dataset.colours)

addEventListener('keydown', event => {
  if (dialog.open || event.ctrlKey || event.metaKey || event.altKey || event.repeat) return
  if (event.key === '1') setView('follow')
  if (event.key === '2') setView('field')
  if (event.key === '3') setView('prematch')
  if (event.key.toLowerCase() === 't') setTheme(document.documentElement.dataset.theme === 'day' ? 'night' : 'day')
})

// Teams dialog

const dialog = $('#roster')
const save = $('#roster [type=submit]')
const inputs = side => $$(`#roster [data-side=${side}] input`)
const SOURCES = {
  schedule: 'From the event schedule. Teams saved here replace it until the next scheduled match.',
  manual: 'Typed in by hand. Used until the next scheduled match.',
}

for (const opener of $$('[data-open]')) opener.onclick = openRoster
$('#roster-cancel').onclick = () => dialog.close()

function openRoster() {
  const { roster } = snapshot
  for (const side of ['red', 'blue']) {
    inputs(side).forEach((input, i) => {
      input.value = roster[side][i] ?? ''
      input.parentElement.hidden = i > 2 && !input.value // only alliances with a backup robot have a fourth
    })
  }
  $('#roster-source').textContent = roster.red.length + roster.blue.length ? SOURCES[roster.source] : 'No teams entered yet.'
  $('#roster-error').textContent = ''
  dialog.showModal()
}

$('#roster form').onsubmit = async event => {
  event.preventDefault()
  if (save.ariaBusy === 'true') return
  save.ariaBusy = 'true'
  save.textContent = 'Saving'
  const error = await saveTeams()
  save.ariaBusy = 'false'
  save.textContent = 'Save teams'
  $('#roster-error').textContent = error
  if (!error) return dialog.close()
  const mentioned = error.split(/[^\w.-]+/)
  $$('#roster input').findLast(input => input.value && mentioned.includes(input.value))?.select()
}

/** Returns what went wrong, or an empty string. */
async function saveTeams() {
  const typed = side => inputs(side).map(input => input.value.trim()).filter(Boolean)
  const [red, blue] = [typed('red'), typed('blue')]
  const odd = [...red, ...blue].find(team => !/^\d+$/.test(team))
  if (odd) return `${odd} is not a team number`
  try {
    const reply = await fetch('/api/roster', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ red: red.map(Number), blue: blue.map(Number) }),
      signal: AbortSignal.timeout(5000),
    })
    return reply.ok ? '' : (await reply.json()).error
  } catch {
    return 'The robot did not answer. Check the connection and save again'
  }
}

setView(viewInAddress())
setTheme(document.documentElement.dataset.theme)
setInterval(tick, REPAINT)
connect()
