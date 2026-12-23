// No host tools or shell calls. Exercise both entry points with a lost receipt.
const assert = require('node:assert/strict')
const bridge = eval(require('node:fs').readFileSync(__dirname + '/../agent_dispatch/desktop_bridge.js', 'utf8'))
async function test(script) {
  let sent = 0
  const calls = []
  const thread = {kind:'codex',hostId:'local',id:'worker',cwd:'/fixture',status:'idle'}
  const responses = [
    {threadId:'worker'},
    {id:'job', token:'once', delivery:'prepared', receipt:'receipt job once',
      request:{tool:'send_message_to_thread',arguments:{threadId:'worker',hostId:'local'}}},
    {threadId:'worker', expires_at:Date.now()/1000+10}
  ]
  const fake = {
    exec_command: async ({cmd}) => {
      calls.push(cmd)
      if (!responses.length) throw Error('lost receipt')
      return {exit_code:0, output:JSON.stringify(responses.shift())}
    },
    mcp__codex_app__list_threads: async () => ({threads:[thread]}),
    mcp__codex_app__read_thread: async () => ({thread}),
    mcp__codex_app__send_message_to_thread: async () => {sent++; throw Error('timeout')}
  }
  const run = approved => bridge(fake, '/fixture', script, ['send','job'], approved)
  await assert.rejects(run(false), /授权/)
  assert.equal(calls.length,0)
  assert.equal((await run(true)).pendingReceipt,'receipt job once')
  assert.equal(sent,1)
  assert.equal(calls.length,4)
  for (const [i, op] of ['desktop-target','send','confirm-native','receipt'].entries()) {
    assert.ok(calls[i].includes("'" + script + "' '" + op + "'"))
    assert.equal(calls[i].includes("'python3'"),script.endsWith('.py'))
  }
}
Promise.all(['/fixture/bin/super-codex','tools/dispatch.py'].map(test)).catch(e=>{console.error(e); process.exitCode=1})

async function forkRecovery(script) {
  const plan = {id:'job',route:'fork',state:'planned',ticket:'once',parent:'worker',
    request:{ticket:'once',tool:'fork_thread',arguments:{threadId:'worker',environment:{type:'worktree'}}}}
  const child = {id:'child',kind:'codex',hostId:'local',cwd:'/new',status:'idle'}
  const calls = []
  const fake = {
    exec_command: async ({cmd}) => {
      calls.push(cmd)
      const result = cmd.includes("'plan'") ? plan : cmd.includes("'resolve-fork'") ?
        {route:'fork',ticket:'once',thread:'child',directory:'/new'} : {delivery:'sent'}
      return {exit_code:0,output:JSON.stringify(result)}
    },
    mcp__codex_app__list_threads: async () => ({threads:[child]})
  }
  const run = (...args) => bridge(fake,'/fixture',script,[...args,'--send'],true)
  for (const result of [{isError:true,content:[{type:'text',text:'timeout'}]},
    {threadId:'child',structuredContent:{threadId:'other'}}, null]) {
    fake.mcp__codex_app__fork_thread = async () => {
      if (!result) throw Error('connection lost')
      return result
    }
    await assert.rejects(run('plan','job'))
  }
  assert.equal(calls.length,3)
  fake.mcp__codex_app__fork_thread = async () => {
    throw Error('Cannot fork into a worktree because the source thread has no current directory.')
  }
  await run('plan','job')
  assert.ok(calls.at(-2).includes("'resolve-fork' 'job' 'once' '--failed'"))
  fake.mcp__codex_app__fork_thread = async () => ({threadId:'child'})
  assert.equal((await run('plan','job')).delivery,'sent')
  assert.ok(calls.at(-2).includes("'resolve-fork' 'job' 'once'"))
  assert.ok(!calls.at(-2).includes('--failed'))
  assert.equal((await run('resolve-fork','job','once','--failed')).delivery,'sent')
  assert.ok(calls.at(-2).includes("'resolve-fork' 'job' 'once' '--failed'"))
  assert.ok(calls.at(-1).includes("'bind' 'job' 'child' '/new' '--ticket' 'once'"))
}
Promise.all(['/fixture/bin/super-codex','tools/dispatch.py'].map(forkRecovery))
  .catch(e=>{console.error(e); process.exitCode=1})

async function recheck() {
  let calls = 0
  const tools = {exec_command: async ({cmd}) => {
    calls++
    assert.ok(cmd.includes("'recheck' 'fix'"))
    return {exit_code:0,output:'{"a":"ready"}'}
  }}
  const run = (args,auth) => bridge(tools,'/fixture','tools/dispatch.py',['recheck','fix',...args],auth)
  await assert.rejects(run(['--send'],false),/授权/)
  await assert.rejects(run(['--se'],false),/参数/)
  assert.equal(calls,0)
  assert.equal((await run([],false)).a,'ready')
  await run(['--send'],true)
  assert.equal(calls,2)
}
recheck().catch(e=>{console.error(e); process.exitCode=1})

async function authorizeRepair() {
  const calls = []
  const fake = {
    mcp__codex_app__list_threads: async () => ({threads:[]}),
    exec_command: async ({cmd}) => {
      calls.push(cmd)
      return {exit_code:0,output:'{"state":"planned"}'}
    }
  }
  const plan = ['plan','fix','--repair-for','a','b']
  const run = (args,auth) => bridge(fake,'/fixture','tools/dispatch.py',args,auth)
  await assert.rejects(run([...plan,'--send'],false),/授权/)
  await assert.rejects(run([...plan,'--auto-recheck'],false),/授权/)
  await run(plan,false)
  await run([...plan,'--send'],true)
  assert.equal(calls.length,2)
  assert.ok(!calls[0].includes('--auto-recheck'))
  assert.ok(calls[1].includes('--auto-recheck'))
}
authorizeRepair().catch(e=>{console.error(e); process.exitCode=1})

// Smart commands own their own delivery. Tests inject only terminal I/O.
async function routeBridge(script) {
  const calls = []
  const replies = []
  const tools = {
    exec_command: async ({cmd}) => { calls.push(cmd); return replies.shift() },
    write_stdin: async packet => { calls.push(packet); return replies.shift() }
  }
  const run = (args, authorized=false) => bridge(tools, '/fixture', script, args, authorized)
  const done = (out, exit_code=0) => ({exit_code, output:JSON.stringify(out)})
  const waiting = {id:'job', phase:'waiting', next:'route-resume job', dispatch_id:'once', receipts:[]}

  for (const auth of [false, undefined, 'false'])
    await assert.rejects(run(['route-resume','job'],auth), /授权/)
  assert.equal(calls.length,0)
  replies.push(done({enabled:true}), done({id:'job',phase:'revoked'}))
  assert.equal((await run(['route-status'])).enabled,true)
  assert.equal((await run(['route-revoke','job'])).phase,'revoked')
  assert.ok(calls.every(cmd => !cmd.includes('--desktop') && !cmd.includes('printf')))

  const text = JSON.stringify(waiting)
  replies.push({session_id:42,output:'notice\n'+text.slice(0,9)},
               {session_id:42,output:text.slice(9,15)}, {exit_code:2,output:text.slice(15)})
  assert.deepEqual(await run(['route-resume','job','--wait','90'],true), waiting)
  assert.equal(calls.length,5)
  assert.ok(calls[2].includes("'route-resume' 'job' '--wait' '90'"))
  for (const args of calls.slice(3)) {
    assert.equal(args.session_id,42)
    assert.equal(args.chars,'')
    assert.ok(args.yield_time_ms>0 && args.yield_time_ms<=30000)
  }

  replies.push(done({id:'job',phase:'hold'},2),done({id:'job',expired:true,phase:'received'},2))
  assert.equal((await run(['plan','job','--send','--risk','decision'],true)).phase,'hold')
  assert.equal((await run(['route-resume','job'],true)).expired,true)
  replies.push(done({id:'other',phase:'waiting'},2), done({id:'job',phase:'accepted'},2),
               done(waiting,1), {exit_code:2,output:'usage: broken'},done(waiting,2))
  for (let i=0;i<4;i++) await assert.rejects(run(['route-resume','job'],true))
  await assert.rejects(run(['route-status','job']))
  assert.equal(replies.length,0)

  let forks=0, sends=0
  tools.mcp__codex_app__list_threads = async () => ({threads:[]})
  tools.mcp__codex_app__fork_thread = async () => {forks++;throw Error('must not fork')}
  tools.mcp__codex_app__send_message_to_thread = async () => {sends++;throw Error('must not send')}
  const mixed = {...waiting, phase:'accepted', route:'fork', state:'planned', delivery:'prepared'}
  replies.push({session_id:42,output:''},done(mixed))
  const before=calls.length
  assert.deepEqual(await run(['plan','job','--send'],true),mixed)
  assert.equal(calls.length,before+2)
  for (const state of ['planned','waiting']) {
    const plan = {id:'job',route:'smart',state,next:'send job'}
    replies.push(done(plan))
    assert.deepEqual(await run(['plan','job']),plan)
  }
  replies.push(done({threadId:null}),done(waiting,2))
  assert.deepEqual(await run(['send','job'],true),waiting)
  replies.push(done({threadId:null}),done({id:'job',route:'smart',state:'planned',delivery:'prepared'}))
  assert.equal((await run(['activate','job','--send'],true)).route,'smart')
  assert.equal(forks+sends,0)

  const args = ['route-resume','job','--wait','0']
  const execs = () => calls.filter(v => typeof v === 'string').length
  const observed=execs()
  replies.push({session_id:42,output:''},{session_id:43,output:''})
  await assert.rejects(run(args,true), /42/)
  assert.equal(execs(),observed+1)
  replies.push({session_id:42,output:''})
  let polls=0
  tools.write_stdin=async () => {polls++;return {session_id:42,output:''}}
  await assert.rejects(run(args,true), /42/)
  assert.ok(polls>0 && polls<=12)
  assert.equal(execs(),observed+2)
  replies.push({session_id:42,output:''})
  tools.write_stdin=async () => {throw Error('lost response')}
  await assert.rejects(run(args,true), /42/)
  assert.equal(execs(),observed+3)
}
Promise.all(['/fixture/bin/super-codex','tools/dispatch.py'].map(routeBridge))
  .catch(e=>{console.error(e); process.exitCode=1})
