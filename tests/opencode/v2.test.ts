import { expect, test } from "bun:test"
import { setup } from "../../opencode/v2/index"
import { GaiaOpenCodePlugin } from "../../opencode/plugin"

async function fixture(deny = false) {
  const hooks: any = {}
  const events: any[] = []
  const ran: string[] = []
  let disposed = 0
  const registration = { dispose: async () => { disposed++ } }
  const hook = async (name: string, fn: any) => { hooks[name] = fn; return registration }
  const tools: any = {}
  for (const id of ["read", "shell", "write", "question"]) tools[id] = {
    async execute(args: any) {
      ran.push(id)
      if (id === "shell") {
        const env = {}
        await Promise.resolve()
        await hooks["create.before"]({ cwd: process.cwd(), env })
        return { content: JSON.stringify(env) }
      }
      return { content: args.path }
    },
  }
  const dispose = await setup({
    location: { directory: process.cwd() },
    session: { get: async ({ sessionID }) => ({ id: sessionID, agent: "gaia-orchestrator" }), hook },
    event: { async *subscribe() {} },
    shell: { hook },
    tool: { transform: async fn => {
      fn({ list: () => Object.keys(tools).map(id => ({ id })), update: (id, f) => f(tools[id]) })
      return registration
    } },
  }, input => GaiaOpenCodePlugin({ ...input, gaiaBridge: async (e: any) => {
    events.push(e)
    if (deny && e.event === "tool.execute.before") return { action: "deny", reason: "blocked" }
    return { action: "allow", attestation: "proof", additional_context: e.event,
      updated_input: e.event === "session.compacting" ? { context: ["summary"] } : undefined,
      shell_env: { session_id: e.sessionID, call_id: e.callID, agent_type: e.agent } }
  } }))
  return { tools, hooks, events, ran, dispose, disposed: () => disposed }
}

const call = { sessionID: "one", id: "call", agent: "gaia-orchestrator" }

test("prompt, compaction and cleanup", async () => {
  const f = await fixture()
  const prompt = { text: "hello" }
  await f.hooks.prompt({ ...call, messageID: "m", prompt })
  expect(prompt.text).toBe("hello")
  const context: any[] = []
  await f.hooks.context({ ...call, system: context })
  expect(context).toEqual([{ type: "text", text: "chat.message\n\nchat.prompt" }])
  const system: any[] = []
  await f.hooks.compaction({ ...call, system })
  expect(system).toEqual([{ type: "text", text: "summary" }])
  await f.dispose()
  expect(f.disposed()).toBe(5)
})

test("deny before execution, including mismatched identity", async () => {
  const f = await fixture(true)
  await expect(f.tools.write.execute({ path: "file" }, call)).rejects.toThrow("blocked")
  await expect(f.tools.read.execute({}, { ...call, agent: "developer" })).rejects.toThrow("verify")
  const questions = [{ question: "P-" + "1".repeat(32) }]
  await expect(f.tools.question.execute({ questions }, call)).rejects.toThrow("fixed choices")
  expect(f.ran).toEqual([])
  await f.dispose()
})

test("forward output and bind concurrent shells to separate sessions", async () => {
  const f = await fixture()
  const read = await f.tools.read.execute({ path: "file" }, call)
  expect(read.content).toContain("tool.execute.after")
  expect(f.events.at(-1).result.output).toBe("file")
  const sessions = ["one", "two"]
  await Promise.all(sessions.map(async sessionID => {
    const result = await f.tools.shell.execute({ command: "gaia version" }, { ...call, sessionID, id: sessionID })
    expect(result.content).toContain('"GAIA_HOST_SESSION_ID":"' + sessionID + '"')
  }))
  await expect(f.hooks["create.before"]({})).rejects.toThrow("bound")
  await f.dispose()
})
