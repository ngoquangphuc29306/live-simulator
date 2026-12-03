// Agent Console. All server text goes in through textContent, never innerHTML.
const $ = (id) => document.getElementById(id)
const money = (value) => `${Number(value).toLocaleString('vi-VN')}đ`
const VERDICT = { PASS: '✅', UNKNOWN: '⏳', FAIL: '❌' }
const STATUS = {
  DRAFT: 'nháp', WATCHING: 'đang theo dõi', EVALUATING: 'đang đánh giá', WAITING_REPLY: 'chờ shop trả lời',
  ASKING_USER: 'cần bạn trả lời', AWAITING_CONFIRMATION: 'chờ bạn xác nhận', ORDERING: 'đang đặt đơn',
  ORDERED: 'đã đặt đơn', CANCELLED: 'đã huỷ', ENDED: 'đã kết thúc',
}
const FINISHED = ['ORDERED', 'CANCELLED', 'ENDED']

let taskId = localStorage.getItem('taskId')
let view = null
let source = null
let poll = null
let listTimer = null

async function api(path, body, method = "POST") {
  const response = await fetch(`/api${path}`, body === undefined ? undefined : {
    method, headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw Object.assign(new Error(data.message || 'Có lỗi, thử lại sau'), { status: response.status })
  return data
}

const listItem = (text) => Object.assign(document.createElement('li'), { textContent: text })

function show(error) {
  $('error').textContent = error ? error.message : ''
  $('error').hidden = !error
}

// Runs a user action; the button stays off until it finishes so a double click sends once.
async function run(button, action) {
  button.disabled = true
  try {
    show(null)
    await action()
    await refresh()
    await loadTasks()
  } catch (error) {
    show(error)
  } finally {
    button.disabled = false
  }
}

function render() {
  const { task, status } = view
  $('empty').hidden = true
  $('task').hidden = false
  $('status').textContent = `· ${STATUS[status] || status}`
  const specs = (view.spec_labels || []).map(LiveHuntFormat.condition).filter(Boolean)
  $('summary').textContent = `“${task.text}” — tối đa ${money(task.hard.maxTotalVnd)}, số lượng ${task.quantity}` +
    (specs.length ? ` · ${specs.join(', ')}` : '')
  $('clarifications').replaceChildren(...task.clarifications.map(listItem))
  $('open-live').href = /^https?:\/\//.test(task.liveUrl) ? task.liveUrl : '#'
  $('start').hidden = status !== 'DRAFT'
  $('start').disabled = task.clarifications.length > 0
  $('stop').hidden = status === 'DRAFT' || FINISHED.includes(status)
  $('cancel-order').hidden = status !== 'ORDERED' || !view.order?.order_id

  const conditions = Object.entries(view.evaluation || {}).flatMap(([key, verdict]) => {
    const label = LiveHuntFormat.condition(key)
    return label ? [`${label} ${VERDICT[verdict] || '⏳'}`] : []
  })
  $('conditions').textContent = [view.candidate && `Ứng viên: ${view.candidate}`, conditions.join(' · ')].filter(Boolean).join(' — ')

  const facts = view.task?.buyerFacts || []
  $('disclosures').hidden = !facts.length || FINISHED.includes(view.status)
  $('fact-list').replaceChildren(...facts.map(fact => {
    const shared = fact.publicText
    const row = listItem(shared || fact.content)
    const button = Object.assign(document.createElement('button'), {
      type: 'button', className: 'ghost', textContent: shared ? 'Thu hồi chia sẻ' : 'Duyệt câu chia sẻ',
    })
    button.onclick = () => {
      const text = shared ? null : window.prompt('Shop sẽ nhận đúng nội dung bạn duyệt', fact.content)
      if (!shared && !text?.trim()) return
      run(button, () => api(`/tasks/${taskId}/buyer-facts/${encodeURIComponent(fact.factId)}`, {public_text: text}, 'PUT'))
    }
    row.append(button)
    return row
  }))
  $('notes').replaceChildren(...(view.notes || []).map(listItem))
  $('card').hidden = !view.card
  if (view.card) {
    const voucher = view.card.voucher_applied ? `, đã áp mã ${view.card.voucher_applied}` : ''
    $('card-text').textContent = `${view.card.name || 'Đề xuất đặt đơn'}: tổng ${money(view.card.total)}${voucher}, thanh toán khi nhận hàng.`
    $('card-evidence').replaceChildren(...(view.card.evidence || []).map(listItem))
    $('confirm').textContent = `Xác nhận ${money(view.card.total)}`
  }
  $('question').hidden = !view.question_for_user
  const needsPublicReply = view.question_for_user?.reason_code === 'SELLER_NEEDS_CONTEXT'
  $('public-reply-label').hidden = !needsPublicReply
  if ($('public-reply').dataset.question !== view.question_for_user?.question_id) {
    $('public-reply').value = ''
    $('public-reply').dataset.question = view.question_for_user?.question_id || ''
  }
  if (view.question_for_user) $('question-text').textContent = view.question_for_user.text
  $('order').hidden = !view.order
  if (view.order) $('order').textContent = `Đơn ${view.order.order_code || ''}: ${money(view.order.total)}`
}

// Every task of this connection, so a running one can always be reopened to confirm or stop it.
async function loadTasks() {
  const { tasks } = await api('/tasks')
  $('history').hidden = tasks.length < 2
  clearTimeout(listTimer)
  if (tasks.some((task) => task.status !== 'DRAFT' && !FINISHED.includes(task.status))) {
    listTimer = setTimeout(() => loadTasks().catch(show), 4000)
  }
  $('tasks').replaceChildren(...tasks.map((task) => {
    const button = Object.assign(document.createElement('button'), {
      type: 'button', className: 'ghost', textContent: `${task.text} · ${STATUS[task.status] || task.status}`,
    })
    button.setAttribute('aria-current', String(task.taskId === taskId))
    button.onclick = () => {
      follow(task.taskId)
      show(null)
      refresh().then(loadTasks).catch(show)
    }
    const item = document.createElement('li')
    item.append(button)
    return item
  }))
  return tasks
}

async function refresh() {
  if (!taskId) return
  const id = taskId
  const next = await api(`/tasks/${id}`)
  // The user may have opened another task while this answer was on its way.
  if (id !== taskId) return
  view = next
  render()
  if (view.status !== 'DRAFT' && !source) listen()
  if (view.status !== 'DRAFT' && !FINISHED.includes(view.status) && !poll) poll = setInterval(() => refresh().catch(show), 1500)
  if (FINISHED.includes(view.status)) {
    clearInterval(poll)
    poll = null
  }
}

function listen() {
  $('timeline').replaceChildren()
  source = new EventSource(`/api/tasks/${taskId}/timeline`)
  // A reconnect resends the whole list, so start over each time the stream opens.
  source.onopen = () => $('timeline').replaceChildren()
  source.onmessage = (message) => {
    const entry = JSON.parse(message.data)
    const time = new Date(entry.at).toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    const item = listItem(LiveHuntFormat.timeline(entry.text))
    item.prepend(Object.assign(document.createElement('time'), { textContent: `${time} `, dateTime: entry.at }))
    $('timeline').append(item)
    item.scrollIntoView({ block: 'nearest' })
  }
  source.addEventListener('end', () => source.close())
}

function follow(id) {
  source?.close()
  source = null
  clearInterval(poll)
  poll = null
  taskId = id
  localStorage.setItem('taskId', id)
  $('timeline').replaceChildren()
}

$('form').addEventListener('submit', (event) => {
  event.preventDefault()
  run(event.submitter, async () => {
    const permissions = {}
    for (const box of document.querySelectorAll('input[data-scope]')) permissions[box.name] = box.checked
    const created = await api('/tasks/draft', {
      text: $('text').value.trim(), live_url: $('live_url').value.trim(), shop_url: $('shop_url').value.trim() || null,
      quantity: Number($('quantity').value), max_total_vnd: Number($('max_total_vnd').value),
      public_statements: [$('public_statement').value.trim()].filter(Boolean),
      close_mode: $('close_mode').value, permissions,
    })
    $('public_statement').value = ''
    follow(created.task.taskId)
  })
})

$('start').onclick = (e) => run(e.target, () => api(`/tasks/${taskId}/start`, {}))
$('stop').onclick = (e) => run(e.target, () => api(`/tasks/${taskId}/stop`, {}))
$('cancel-order').onclick = (e) => view.order && confirm('Huỷ đơn này?') &&
  run(e.target, () => api(`/tasks/${taskId}/orders/${view.order.order_id}/cancel`, {}))
// A poll may have removed the card or question just before the click; then there is nothing to send.
const onCard = (action) => (e) => view.card && run(e.target, () => api(`/tasks/${taskId}/${action}`, { card_id: view.card.card_id }))
$('confirm').onclick = onCard('confirm')
$('reject').onclick = onCard('reject')
const reply = (button, allowed) => {
  const question = view.question_for_user
  if (!question) return
  run(button, () => api(`/tasks/${taskId}/answer`, {
    question_id: question.question_id,
    answer: allowed ? 'yes' : 'no',
    public_reply: allowed && question.reason_code === 'SELLER_NEEDS_CONTEXT' ? $('public-reply').value.trim() || null : null,
    grant_permission: allowed ? question.permission : null,
  }))
}
$('allow').onclick = (e) => reply(e.target, true)
$('deny').onclick = (e) => reply(e.target, false)

async function boot() {
  let me
  try {
    me = await api('/me')
  } catch (error) {
    $('connect').hidden = false
    if (new URLSearchParams(location.search).has('error')) $('connect-error').hidden = false
    return
  }
  $('app').hidden = false
  $('account').textContent = `Đã kết nối · giới hạn ${me.limits.maxOrderTotalVnd ? money(me.limits.maxOrderTotalVnd) : 'không đặt'}`
  $('address').hidden = me.hasDefaultAddress !== false
  for (const box of document.querySelectorAll('input[data-scope]')) {
    if (!me.scopes.includes(box.dataset.scope)) {
      box.checked = false
      box.disabled = true
    }
  }
  try {
    // Open the task that is still running, even from another browser; else the last one looked at.
    const tasks = await loadTasks()
    const running = tasks.find((task) => task.status !== 'DRAFT' && !FINISHED.includes(task.status))
    if (running) follow(running.taskId)
    else if (!tasks.some((task) => task.taskId === taskId)) taskId = null
    await refresh()
    await loadTasks()
  } catch (error) {
    show(error)
  }
}

boot()
