// Evaluate this expression only from the trusted local Super-Codex checkout.
// All desktop calls are injected so the contract suite never contacts real threads.
(async function dispatchDesktop(tools, cwd, script, argv, authorized = false) {
  const [action, id] = argv
  const routeControl = ['route-status','route-resume','route-revoke'].includes(action)
  if (!routeControl && !['candidates', 'plan', 'bind', 'activate', 'send', 'sync',
                         'rollover', 'resolve-fork', 'recheck'].includes(action))
    throw Error('Unsupported desktop operation')
  const sending = action === 'send' || action === 'route-resume' || argv.includes('--send')
  if ((sending || argv.includes('--auto-recheck')) && authorized !== true) throw Error('发送须用户直接授权')
  const routedSend = sending && ['plan','activate','send','route-resume'].includes(action)
  const smartOptions = (routedSend || action === 'plan') &&
    argv.some(v => /^--(?:wait|risk|request-id)(?:=|$)/.test(v))
  const paused = out => out?.expired === true || ['hold','waiting','revoked','closed'].includes(out?.phase)
  const smartResult = out => out?.route === 'smart' || paused(out) || out?.phase === 'accepted' ||
    (out?.phase && out.dispatch_id && Array.isArray(out.receipts))
  const quote = value => "'" + value.replaceAll("'", "'\\''") + "'"
  async function cli(args, packet) {
    const stdin = packet === undefined ? '' : 'printf %s ' + quote(JSON.stringify(packet)) + ' | '
    const runner = script.split('/').at(-1) === 'super-codex' ? [script] : ['python3', script]
    const cmd = stdin + [...runner, ...args].map(quote).join(' ')
    let result = await tools.exec_command({workdir: cwd, cmd, max_output_tokens: 24000, yield_time_ms: 30000})
    let output = result.output || ''
    const session = result.session_id
    if (session != null) {
      // Only drain the original process. The smart CLI allows up to 300 s
      // in --wait, plus startup/receipt overhead. Never replay the command.
      const pending = () => Error('原命令结果待核，保留 session_id ' + session + '，禁止重发')
      if (!Number.isSafeInteger(session) || session <= 0) throw pending()
      const wait = args.findIndex(v => v === '--wait' || v.startsWith('--wait='))
      const seconds = wait < 0 ? 90 : Number(args[wait].split('=')[1] ?? args[wait+1])
      const limit = Number.isInteger(seconds) && seconds >= 0 ? Math.min(11, Math.ceil(seconds/30)+1) : 1
      for (let i=0; result.session_id != null; i++) {
        if (i >= limit || result.session_id !== session || result.exit_code != null) throw pending()
        try {
          result = await tools.write_stdin({session_id:session, chars:'', max_output_tokens:24000,
                                            yield_time_ms:30000})
          output += result.output || ''
        } catch { throw pending() }
      }
      if (!Number.isInteger(result.exit_code)) throw pending()
    }
    const held = result.exit_code === 2 && routedSend && args[0] === action
    if (result.exit_code !== 0 && !held) throw Error(output || '调度结果不明，先核查台账')
    const out = readJSON([{type:'text', text:output.trim().split('\n').at(-1)}])
    if (held && !paused(out)) throw Error('等待回执不明，禁止重发')
    if (args[0] === action && action !== 'route-status' &&
        (routeControl || smartOptions || smartResult(out)) && (!id || out?.id !== id))
      throw Error('智能路由回执与任务不匹配，禁止重发')
    return out
  }
  function readJSON(blocks) {
    if (!Array.isArray(blocks) || blocks.length !== 1 || blocks[0].type !== 'text'
        || Object.keys(blocks[0]).some(k => !['type','text','annotations','_meta'].includes(k)))
      throw Error('原生响应格式不明')
    const text = blocks[0].text
    if (typeof text !== 'string') throw Error('缺少文本')
    const parsed = JSON.parse(text)
    // JSON.parse keeps only the last value. Check keys in every object, including status.
    const stack = []
    for (const [token] of text.matchAll(/"(?:\\.|[^"\\])*"\s*:?|[{}]/g)) {
      if (token === '{') stack.push(new Set())
      else if (token === '}') stack.pop()
      else if (token.endsWith(':')) {
        const key = JSON.parse(token.slice(0, -1))
        if (stack.at(-1).has(key)) throw Error('原生响应重复键')
        stack.at(-1).add(key)
      }
    }
    return parsed
  }
  function minimal({kind, hostId, id, cwd, status, activeFlags}) {
    const flags = [activeFlags, status?.activeFlags].filter(v => v !== undefined)
    if (!flags.every(Array.isArray)) throw Error('活动标记不明')
    return {kind, hostId, id, cwd, status: typeof status === 'string' ? status : status?.type,
            activeFlags: flags.flat()}
  }
  function observations(raw, target, detail) {
    const key = detail ? 'thread' : 'threads'
    const sources = []
    if (key in raw) sources.push(raw)
    if ('structuredContent' in raw) sources.push(raw.structuredContent)
    if ('content' in raw) sources.push(readJSON(raw.content))
    for (const part of [raw, ...sources]) {
      if (!part || typeof part !== 'object' || part.error || part.isError
          || part.status || part.activeFlags?.length) throw Error('桌面只读查询失败')
    }
    const groups = sources.map(part => {
      const rows = detail ? [part.thread] : part.threads.filter(t =>
        target ? t.id === target : t.kind === 'codex' && t.hostId === 'local')
      return rows.map(minimal)
    })
    if (!groups.length || groups.some(rows => JSON.stringify(rows) !== JSON.stringify(groups[0])))
      throw Error('桌面状态来源冲突')
    const rows = groups[0]
    if (target && (rows.length > 1 || rows.some(t => t.id !== target || t.hostId !== 'local' || t.kind !== 'codex')))
      throw Error('桌面目标不匹配')
    return rows
  }
  async function observe(target, refresh = false) {
    const observed_at = Date.now() / 1000
    let rows = refresh ? [] :
      observations(await tools.mcp__codex_app__list_threads({limit: 50}), target, false)
    if (target && (!rows.length || rows[0].status === 'notLoaded' && !rows[0].activeFlags.length)) {
      const details = observations(await tools.mcp__codex_app__read_thread({
        threadId: target, hostId: 'local', includeTurns: false
      }), target, true)
      if (rows.length && rows[0].cwd !== details[0].cwd) throw Error('桌面目录变化')
      rows = details
    }
    return {observed_at, threads: rows}
  }
  async function rotate() {
    let state = await cli(['rollover', id])
    if (!sending) return state
    if (state.phase === 'reserved') {
      const raw = await tools.mcp__codex_app__list_projects({})
      const sources = [raw, raw.structuredContent, raw.content && readJSON(raw.content)]
        .filter(v => v && Array.isArray(v.projects))
      const ids = sources.map(v => v.projects.filter(p => p.projectKind === 'local' &&
        p.path === cwd && p.rootPaths?.includes(cwd)).map(p => p.projectId))
      if (raw.isError || raw.error || !ids.length || !ids[0][0] ||
          ids.some(group => group.length !== 1 || group[0] !== ids[0][0]))
        throw Error('换班项目未唯一匹配主目录')
      if (typeof tools.mcp__codex_app__create_thread !== 'function')
        throw Error('当前桌面无法创建，保留换班预留')
      state = await cli(['rollover', id, '--create'])
      if (state.create) {
        // Creation is a single-use bootstrap. Its response is never permission
        // to send. A successful worker must register itself from its own cwd.
        try {
          await tools.mcp__codex_app__create_thread({
            target: {type:'project', projectId:ids[0][0], environment:{type:'worktree',
              startingState:{type:'branch',branchName:state.branch}}},
            title:'接班 · '+id, prompt:state.prompt
          })
        } catch { /* Creation may already have happened. Only inspect registration. */ }
      }
    }
    for (let i=0; i<16 && ['creating','arrived'].includes(state.phase); ++i) {
      if (i) await new Promise(resolve => setTimeout(resolve, 1000))
      state = await cli(['rollover', id])
    }
    if (state.phase === 'ready')
      return dispatchDesktop(tools,cwd,script,['bind',id,state.thread,state.directory,'--ticket',state.ticket,'--send'],true)
    if (state.phase === 'bound' && ['pending','native'].includes(state.delivery))
      return dispatchDesktop(tools,cwd,script,['send',id],true)
    return {...state, next:['creating','arrived'].includes(state.phase) ?
      '等待登记或空闲，原命令 rollover 接续，禁止重复创建' : undefined}
  }
  async function resolveFork(ticket, failed, expected, head) {
    const next = await cli(['resolve-fork', id, ticket, ...(failed ? ['--failed'] : []), ...(head ? ['--reviewed-head',head] : [])])
    if (next.route === 'rollover' && failed) return rotate()
    if (next.route !== 'fork' || next.ticket !== ticket || !next.thread || !next.directory ||
        expected && expected !== next.thread) throw Error('分叉回执冲突，暂停')
    return dispatchDesktop(tools, cwd, script,
      ['bind', id, next.thread, next.directory, '--ticket', ticket, '--send'], true)
  }
  async function fork(out) {
    const request = out.request
    if (out.id !== id || !out.ticket || request?.ticket !== out.ticket ||
        request.tool !== 'fork_thread' || !out.parent || request.arguments.threadId !== out.parent ||
        request.arguments.environment?.type !== 'worktree') throw Error('分叉预留不匹配')
    // A thrown transport error can follow successful creation. Never replay the call.
    const missingCwd = 'Cannot fork into a worktree because the source thread has no current directory.'
    let raw
    try {
      raw = await tools.mcp__codex_app__fork_thread(request.arguments)
    } catch (error) {
      if (error?.message === missingCwd && !error.cause && !error.threadId && !error.thread)
        return resolveFork(out.ticket, true)
      throw error
    }
    if (raw.isError === true) {
      const message = raw.content?.[0]?.text
      if (Object.keys(raw).some(k => !['isError','content','_meta'].includes(k)) ||
          raw.content?.length !== 1 || raw.content[0].type !== 'text' ||
          typeof message !== 'string' ||
          message !== missingCwd &&
          !/^(failed to fork thread|thread fork failed|fork_thread failed|分叉失败|无法分叉会话)[.!。]?$/i.test(message.trim()))
        throw Error('分叉错误未确认，暂停')
      return resolveFork(out.ticket, true)
    }
    const parts = [raw, raw.structuredContent, raw.content && readJSON(raw.content)].filter(Boolean)
    const ids = parts.flatMap(p => [p.threadId, p.thread?.id, p.id]).filter(v => v !== undefined)
    if (parts.some(p => p.error || p.isError || p.success === false) ||
        !ids[0] || ids.some(v => v !== ids[0])) throw Error('分叉回执不明，暂停')
    return resolveFork(out.ticket, false, ids[0])
  }
  // Smart-only arguments need no legacy desktop observation or second delivery.
  if (routeControl || smartOptions) return cli(argv)
  if (action === 'resolve-fork') {
    if (argv.length === 7 && argv[2] && argv[3] === '--failed' && argv[4] === '--reviewed-head' &&
        /^[a-f0-9]{7,40}$/.test(argv[5]) && argv[6] === '--send')
      return resolveFork(argv[2], true, undefined, argv[5])
    if (!sending || !argv[2] || ![['--send'], ['--failed','--send']].some(
      tail => JSON.stringify(tail) === JSON.stringify(argv.slice(3)))) throw Error('需要凭据和发送授权')
    return resolveFork(argv[2], argv[3] === '--failed')
  }
  if (action === 'recheck') {
    if (argv.length !== 2 && !(argv.length === 3 && argv[2] === '--send')) throw Error('接续参数无效')
    if (script.split('/').at(-1) === 'super-codex') throw Error('接续须使用项目 Python 入口')
    return cli(argv)
  }
  if (action === 'rollover') return rotate()
  if (action === 'plan' && sending && authorized && argv.includes('--repair-for') &&
      !argv.includes('--auto-recheck') && script.split('/').at(-1) !== 'super-codex')
    argv = [...argv, '--auto-recheck']
  const sourceIndex = argv.findIndex(v => v === '--follow' || v === '--reuse')
  const source = sourceIndex >= 0 ? argv[sourceIndex + 1] :
    ['activate', 'sync', 'send'].includes(action) ? id : null
  const meta = source ? await cli(['desktop-target', source]) : null
  const target = action === 'bind' ? argv[2] : meta?.worker_count >= 2 ? null : meta?.threadId
  const out = await cli([...argv, '--desktop'], await observe(target))
  // A selected CLI already owns all smart sends, including duplicate and
  // paused requests. Preserve the separate legacy rollover phase 'reserved'.
  if (smartResult(out)) return out
  if (sending && ['plan','activate'].includes(action) && out.route === 'fork' && out.state === 'planned')
    return fork(out)
  if (out.route === 'rollover' && out.state === 'planned' && sending) return rotate()
  if (!sending || out.skipped || out.delivery !== 'prepared') return out
  const request = out.request
  if (out.id !== id || !out.token || request?.tool !== 'send_message_to_thread'
      || request.arguments.hostId !== 'local') throw Error('原生预留不匹配')
  const check = await cli(['confirm-native', id, out.token], await observe(request.arguments.threadId, true))
  if (check.threadId !== request.arguments.threadId || !(Date.now()/1000 < check.expires_at))
    throw Error('预留已失效，不发送')
  // The bridge only removes private fields. The selected CLI owns target binding, evidence
  // collection, and the decision for every position in the same wire format.
  function project(value, role) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null
    const result = {}
    for (const key of ['threadId', 'turnId', 'hostId', 'status']) {
      if (!(key in value)) continue
      result[key] = typeof value[key] === 'string' && value[key].length <= 128 ? value[key] : null
    }
    for (const key of ['submitted', 'success', 'isError', 'error']) {
      if (key in value) result[key] = typeof value[key] === 'boolean' ? value[key] : null
    }
    if (role === 'envelope') {
      if ('structuredContent' in value) result.structuredContent = project(value.structuredContent, 'payload')
      if ('content' in value) result.content = Array.isArray(value.content)
        ? value.content.map(block => project(block, 'block')) : null
    } else if (role === 'block') {
      if (value.type !== 'text') return null
      result.type = 'text'
      if (Object.keys(value).some(k => !['type','text','annotations','_meta'].includes(k)))
        result.isError = true
      try { result.text = projectText(value.text) } catch { result.text = null }
    } else if ('content' in value || 'structuredContent' in value) result.isError = true
    return result
  }
  function projectText(text) {
    if (typeof text !== 'string') return null
    // Number keys before parsing. Preserve duplicate occurrences, even escaped
    // keys, so their treatment is identical to the direct JSON stdin path.
    const names = []
    const numbered = text.replace(/"(?:\\.|[^"\\])*"\s*:?/g, token => {
      if (!token.endsWith(':')) return token
      names.push(JSON.parse(token.slice(0,-1)))
      return '"' + (names.length-1) + '":'
    })
    const value = JSON.parse(numbered)
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null
    const parts = []
    for (const [index, scalar] of Object.entries(value)) {
      const key = names[index]
      const filtered = project({[key]:scalar}, 'payload')
      for (const [k, v] of Object.entries(filtered)) parts.push(JSON.stringify(k) + ':' + JSON.stringify(v))
    }
    try { readJSON([{type:'text', text}]) } catch { parts.push('"isError":true') }
    return '{' + parts.join(',') + '}'
  }
  let receipt = {}
  try {
    receipt = project(await tools.mcp__codex_app__send_message_to_thread(request.arguments), 'envelope')
  } catch { /* A throw may follow submission. Never retry the send. */ }
  try {
    return await cli(['receipt', id, out.token], receipt)
  } catch {
    return {id, pendingReceipt: out.receipt, stdin: receipt, warning: '仅补登回执，禁止重发'}
  }
})
