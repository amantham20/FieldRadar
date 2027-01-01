// The pre-match tab: what the robot can check by itself, its CAN wiring, and a list to tick by hand.
// Everything is changed in place, as someone may be scrolling or ticking while answers arrive.

const POLL = 500
const TIMEOUT = 2000
const OLD = 1500 // ms without an answer before what is shown counts as old

const WORDS = { ok: 'OK', look: 'Look at this', stop: 'Fix this', unknown: 'Not known' }

const $ = selector => document.querySelector(selector)

function put(target, key, value) {
  if (target[key] !== value) target[key] = value
}

/** An element with children; text only ever goes in as text. */
function make(tag, className = '', ...children) {
  const element = document.createElement(tag)
  if (className) element.className = className
  element.append(...children)
  return element
}

function makeIcon() {
  const icon = $('#pm-top .pm-icon').cloneNode(true)
  icon.removeAttribute('data-level')
  return icon
}

function setIcon(icon, level) {
  if (icon.dataset.level === level) return
  icon.dataset.level = level
  icon.firstElementChild.setAttribute('href', `#pm-${level in WORDS ? level : 'unknown'}`)
}

/** Makes the children of `parent` match `items`, reusing and not moving those already there. */
function list(parent, items, keyOf, create, fill) {
  const old = new Map([...parent.children].map(child => [child.key, child]))
  const used = new Set()
  const wanted = items.map(item => {
    let key = keyOf(item)
    while (used.has(key)) key += '+'
    used.add(key)
    const child = old.get(key) ?? Object.assign(create(item), { key })
    fill(child, item)
    return child
  })
  for (const [key, child] of old) if (!used.has(key)) child.remove()
  wanted.forEach((child, i) => {
    if (parent.children[i] !== child) parent.insertBefore(child, parent.children[i] ?? null)
  })
}

export function matchName(match) {
  const [, level, number] = match?.match(/^(qm|sf)(\d+)$/) ?? []
  return level ? `${level === 'qm' ? 'Qual' : 'Playoff'} ${number}` : match
}

// Asking the robot

let open = false
let openedAt = 0
let asking = false
let failed = false
let data = null
let heard = -Infinity

export function openPrematch(yes) {
  if (yes === open) return
  open = yes
  $('#prematch-view').hidden = !open
  if (!open) return
  openedAt = performance.now()
  failed = false
  beat()
}

setInterval(beat, POLL)

function beat() {
  if (!open) return
  if (!asking) ask()
  paintTop()
}

async function ask() {
  asking = true
  const edits = saved
  try {
    const reply = await fetch('/api/prematch', { cache: 'no-store', signal: AbortSignal.timeout(TIMEOUT) })
    if (!reply.ok) throw new Error(`${reply.status}`)
    const answer = await reply.json()
    // An answer that set off before a tick was saved would untick it for a moment.
    if (edits !== saved && data) answer.checklist = data.checklist
    data = answer
    heard = performance.now()
    failed = false
  } catch {
    failed = true
  } finally {
    asking = false
  }
  if (!open) return
  if (!failed) paint()
  paintTop()
}

// Painting

function paint() {
  $('#pm-can').hidden = $('#pm-side').hidden = false
  paintCan(data.can)
  paintChecks(data.sections)
  paintChecklist()
}

const SIDES = { red: 'red alliance', blue: 'blue alliance' }

function paintTop() {
  const now = performance.now()
  const old = now - heard > OLD
  const silent = old && (failed || now - openedAt > OLD)
  put($('#prematch-view').dataset, 'old', `${old && !!data}`)

  const { level, text } = old ? { level: silent ? 'stop' : 'unknown', text: silent ? 'No answer from the robot' : 'Asking the robot' } : data.verdict
  put($('#pm-top').dataset, 'level', level)
  setIcon($('#pm-top .pm-icon'), level)
  put($('#pm-top h2'), 'textContent', text)
  put($('.pm-old'), 'textContent', !silent ? ''
    : data ? `What is shown is ${ago(now - heard)} old. Check the connection to the robot.`
    : 'Check the connection to the robot.')
  if (!data) return

  const { team, alliance, match, fix } = data
  const plate = $('.pm-match .plate')
  put(plate, 'hidden', !team)
  put(plate, 'textContent', `${team ?? ''}`)
  put($('.pm-match').dataset, 'side', alliance ?? '')
  const name = [matchName(match) || 'No match', SIDES[alliance] ?? 'alliance not known'].join(', ')
  put($('.pm-name'), 'textContent', name)

  list($('#pm-fix'), fix, item => item.text, item => {
    const words = make('span', 'unseen')
    const row = make('li', '', makeIcon(), make('span', '', words, item.text))
    row.words = words
    return row
  }, (row, item) => {
    setIcon(row.firstElementChild, item.level)
    put(row.words, 'textContent', `${WORDS[item.level]}: `)
  })
}

function ago(ms) {
  const seconds = Math.round(ms / 1000)
  return seconds < 120 ? `${seconds} s` : `${Math.round(seconds / 60)} min`
}

function paintCan(can) {
  const loops = can?.loops ?? []
  const reporting = loops.length > 0
  put($('#pm-nocan'), 'hidden', reporting)
  put($('#pm-loops'), 'hidden', !reporting)
  put($('.pm-stale'), 'hidden', !can?.stale)
  put($('#pm-can').dataset, 'stale', `${!!can?.stale}`)

  const sum = key => loops.reduce((total, loop) => total + loop[key], 0)
  put($('.pm-count'), 'textContent', reporting ? `${sum('answering')} of ${sum('total')} answering` : '')
  put($('.pm-bus'), 'hidden', !can?.bus)
  if (can?.bus) {
    setIcon($('.pm-bus .pm-icon'), can.bus.level)
    put($('.pm-bus span'), 'textContent', `roboRIO bus: ${can.bus.detail}`)
  }
  list($('#pm-loops'), loops, loop => loop.name, makeLoop, fillLoop)
}

function makeLoop() {
  const icon = makeIcon()
  const label = make('h3')
  const count = make('p', 'pm-answering')
  const notes = make('ul', 'pm-notes')
  const cable = make('ul', 'pm-cable')
  const loop = make('section', 'pm-loop', make('header', '', icon, label, count), notes, cable)
  // Not called heading: some browsers keep a property of that name on every element.
  return Object.assign(loop, { icon, label, count, notes, cable })
}

function fillLoop(box, loop) {
  setIcon(box.icon, loop.level)
  put(box.label, 'textContent', loop.name)
  put(box, 'ariaLabel', loop.name)
  put(box.count, 'textContent', `${loop.answering} of ${loop.total} answering`)
  put(box.count.dataset, 'short', `${loop.answering < loop.total}`)
  list(box.notes, loop.notes, note => note, note => make('li', '', note), () => {})
  list(box.cable, cableOf(loop), part => part.key, makePart, fillPart)
}

/** Everything along a loop's cable, from the controller outwards. */
function cableOf({ start, devices, cut }) {
  const parts = [{ kind: 'start', key: 'start', text: start || 'Controller' }]
  devices.forEach((device, i) => {
    const past = cut !== null && i >= cut
    if (i === cut) parts.push({ kind: 'break', key: 'break', text: 'Likely break here' })
    if (device.group && device.group !== devices[i - 1]?.group) {
      parts.push({ kind: 'group', key: `group ${i} ${device.group}`, text: device.group, past })
    }
    parts.push({ kind: 'device', key: `device ${device.id} ${device.name}`, past, device })
  })
  parts.push({ kind: 'end', key: 'end', text: 'End of the bus', past: cut !== null })
  return parts
}

function makePart({ kind }) {
  const part = make('li', `pm-${kind}`)
  if (kind === 'device') {
    part.number = make('span', 'pm-id')
    part.name = make('span', 'pm-what')
    part.state = make('span', 'pm-state')
    part.append(part.number, ' ', part.name, ' ', part.state)
  } else {
    part.text = make(kind === 'group' ? 'h4' : 'span')
    part.append(part.text)
  }
  return part
}

const STATES = { lost: 'Not answering', unseen: 'Never seen' }

function fillPart(part, { text, past = false, device }) {
  put(part.dataset, 'past', `${past}`)
  if (!device) return put(part.text, 'textContent', text)
  const { id, name, state, drops } = device
  const said = [STATES[state], drops > 0 && `Dropped out ${drops === 1 ? 'once' : `${drops} times`}`].filter(Boolean)
  put(part.dataset, 'state', state)
  put(part.dataset, 'drops', `${drops > 0}`)
  put(part.number, 'textContent', `#${id}`)
  put(part.name, 'textContent', name)
  put(part.state, 'textContent', said.join('\n'))
}

function paintChecks(sections) {
  list($('#pm-checks'), sections, section => section.title, section => {
    const rows = make('ul')
    return Object.assign(make('section', '', make('h2', '', section.title), rows), { rows })
  }, (box, section) => {
    list(box.rows, section.checks, check => check.name, check => {
      const row = make('li', 'pm-check', makeIcon(), make('span', 'pm-what', check.name), ' ')
      row.words = make('span', 'unseen')
      row.detail = make('span', 'pm-detail')
      row.append(row.words, ' ', row.detail)
      return row
    }, (row, { level, detail }) => {
      setIcon(row.firstElementChild, level)
      put(row.dataset, 'level', level)
      put(row.words, 'textContent', WORDS[level] ?? WORDS.unknown)
      put(row.detail, 'textContent', detail ?? '')
    })
  })
}

// Checklist. A tick shows at once and is taken back if the robot does not save it.

let saved = 0 // how many changes the robot has taken
let sending = Promise.resolve() // one at a time, so that they arrive in the order they were made
const wanted = new Map() // item -> { done }, until the robot has it

const isDone = item => wanted.get(item.text)?.done ?? item.done

function paintChecklist() {
  const items = data.checklist
  list($('#pm-list'), items, item => item.text, ({ text }) => {
    const box = Object.assign(make('input'), { type: 'checkbox' })
    box.onchange = () => change([text], box.checked, { item: text, done: box.checked }, `"${text}"`)
    return Object.assign(make('li', '', make('label', '', box, make('span', '', text))), { box })
  }, (row, item) => put(row.box, 'checked', isDone(item)))

  const done = items.filter(isDone).length
  put($('#pm-ticked'), 'textContent', items.length ? `${done} of ${items.length} ticked` : 'Nothing listed')
  // Not `disabled`, which would throw away keyboard focus.
  put($('#pm-clear'), 'ariaDisabled', `${!done}`)
}

$('#pm-clear').onclick = event => {
  if (event.currentTarget.ariaDisabled === 'true' || !data) return
  change(data.checklist.map(item => item.text), false, { clear: true }, 'Clearing the ticks')
}

function change(items, done, body, what) {
  const edit = { done }
  for (const text of items) wanted.set(text, edit)
  put($('#pm-error'), 'textContent', '')
  paintChecklist()
  sending = sending.then(async () => {
    const error = await post(body)
    if (!error) {
      saved++
      for (const item of data.checklist) if (items.includes(item.text)) item.done = done
    }
    for (const text of items) if (wanted.get(text) === edit) wanted.delete(text)
    if (error) put($('#pm-error'), 'textContent', `${what} was not saved. ${error}`)
    paintChecklist()
  })
}

/** Returns what went wrong, or an empty string. */
async function post(body) {
  try {
    const reply = await fetch('/api/checklist', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(TIMEOUT),
    })
    return reply.ok ? '' : (await reply.json()).error
  } catch {
    return 'The robot did not answer.'
  }
}
