import { expect, mock, test } from "bun:test"

const sent: any[] = []
let answer: (event: any) => any = () => ({ action: "allow" })
mock.module("../../opencode/bridge.ts", () => ({
  bridge: async (event: any) => {
    sent.push(event)
    return answer(event)
  },
}))
const { default: plugin } = await import("../../opencode/index.ts")

// A stand-in OpenCode 2 plugin context recording what the plugin registers, creates and looks up.
function host(parentOf: (sessionID: string) => string | undefined = () => undefined, extra: (sessionID: string) => object = () => ({})) {
  sent.length = 0
  answer = () => ({ action: "allow" })
  const hooks = new Map<string, (event: any) => Promise<void>>()
  const tools: any[] = []
  const synthetics: any[] = []
  const compacted: string[] = []
  const lookups: string[] = []
  const launched: any[] = []
  const subagent = {
    execute: async (input: any, context: any) => {
      launched.push({ input, context })
      await context.progress({ sessionID: "ses-child", status: "running" })
      return { content: [{ type: "text", text: "working in the background" }], metadata: { sessionID: "ses-child", status: "running" } }
    },
  }
  const hook = (namespace: string) => async (name: string, handler: (event: any) => Promise<void>) => {
    hooks.set(`${namespace}.${name}`, handler)
  }
  const ctx = {
    location: { directory: "/workspace" },
    session: {
      hook: hook("session"),
      get: async ({ sessionID }: { sessionID: string }) => {
        lookups.push(sessionID)
        return { id: sessionID, parentID: parentOf(sessionID), ...extra(sessionID) }
      },
      synthetic: async (message: any) => {
        synthetics.push(message)
      },
      compact: async ({ sessionID }: { sessionID: string }) => {
        compacted.push(sessionID)
      },
    },
    tool: {
      hook: hook("tool"),
      transform: async (edit: (editor: any) => void) =>
        edit({
          add: (tool: any) => tools.push(tool),
          update: (name: string, change: (tool: any) => void) => (name === "subagent" ? change(subagent) : undefined),
        }),
    },
    event: { subscribe: async function* () {} },
  }
  return { ctx, hooks, tools, synthetics, compacted, lookups, subagent, launched }
}

test("the default export is the gaia plugin OpenCode 2 loads", () => {
  expect(plugin.id).toBe("gaia")
  expect(typeof plugin.setup).toBe("function")
})

test("setup registers the session, compaction, idle and skill hooks, the compaction tool and a cleanup", async () => {
  const { ctx, hooks, tools } = host()

  const cleanup = await plugin.setup(ctx)

  expect([...hooks.keys()].sort()).toEqual(
    ["session.compaction", "session.experimental.idle", "session.prompt", "tool.execute.after"],
  )
  expect(tools.map((tool) => tool.name)).toEqual(["gaia_compact_when_idle"])
  expect(typeof cleanup).toBe("function")
})

test("a main session's message gets the birth and the lines the bridge returns, before the message", async () => {
  const { ctx, hooks, synthetics } = host()
  answer = () => ({ action: "allow", birth: "## Environment\ncli=/gaia/bin/gaia", additional_context: "~ Your conversation preferences: x" })
  await plugin.setup(ctx)

  await hooks.get("session.prompt")!({ sessionID: "ses-main" })

  expect(sent).toEqual([{ event: "chat.prompt", sessionID: "ses-main", main: true, server: sent[0].server }])
  expect(typeof sent[0].server).toBe("string")
  expect(synthetics).toEqual([
    { sessionID: "ses-main", text: "## Environment\ncli=/gaia/bin/gaia", description: "Gaia session context" },
    { sessionID: "ses-main", text: "~ Your conversation preferences: x", description: "Gaia notices" },
  ])
})

test("an empty answer creates no message, and each server names itself apart", async () => {
  const first = host()
  await plugin.setup(first.ctx)
  await first.hooks.get("session.prompt")!({ sessionID: "ses-main" })
  const firstServer = sent[0].server

  const second = host()
  await plugin.setup(second.ctx)
  await second.hooks.get("session.prompt")!({ sessionID: "ses-main" })

  expect(first.synthetics).toEqual([])
  expect(sent[0].server).not.toBe(firstServer)
})

test("a child session is looked up once and never reaches the bridge", async () => {
  const { ctx, hooks, lookups } = host(() => "ses-parent")
  await plugin.setup(ctx)
  const prompt = hooks.get("session.prompt")!

  await prompt({ sessionID: "ses-child" })
  await prompt({ sessionID: "ses-child" })
  await prompt({})

  expect(lookups).toEqual(["ses-child"])
  expect(sent).toEqual([])
})

test("a compaction adds the bridge's context to the summarizer's system parts", async () => {
  const { ctx, hooks } = host()
  answer = () => ({ action: "allow", updated_input: { context: ["## Backed changes not yet stored"] } })
  await plugin.setup(ctx)
  const event = { sessionID: "ses-main", agent: "gaia-orchestrator", system: [{ type: "text", text: "host" }] }

  await hooks.get("session.compaction")!(event)

  expect(sent).toEqual([{ event: "session.compacting", sessionID: "ses-main", main: true, agent: "gaia-orchestrator" }])
  expect(event.system).toEqual([{ type: "text", text: "host" }, { type: "text", text: "## Backed changes not yet stored" }])
})

test("a main session's skill load is recorded without its content, its shell call is not, and every child call is", async () => {
  const { ctx, hooks } = host((id) => (id === "ses-child" ? "ses-main" : undefined), (id) => (id === "ses-child" ? { agent: "developer" } : {}))
  await plugin.setup(ctx)
  const after = hooks.get("tool.execute.after")!

  await after({ tool: "skill", sessionID: "ses-main", id: "call-1", input: { id: "human-register" }, status: "completed", result: { content: "body" } })
  await after({ tool: "shell", sessionID: "ses-main", id: "call-3", input: { command: "ls" }, status: "completed" })
  await after({ tool: "shell", sessionID: "ses-child", id: "call-4", input: { command: "ls" }, status: "completed",
    result: { content: [{ type: "text", text: "a\n" }], metadata: { exit: 2 } } })
  await after({ tool: "subagent", sessionID: "ses-main", id: "call-6", input: { agent: "developer" }, status: "completed",
    result: { content: [{ type: "text", text: "working" }], metadata: { sessionID: "ses-child", status: "running" } } })

  expect(sent).toEqual([
    { event: "tool.execute.after", sessionID: "ses-main", tool: "skill", input: { id: "human-register" }, id: "call-1",
      result: { output: "", exitCode: 0, metadata: {} } },
    { event: "tool.execute.after", sessionID: "ses-child", tool: "shell", input: { command: "ls" }, id: "call-4",
      result: { output: "a\n", exitCode: 2, metadata: { exit: 2 } }, agent: "developer", agentID: "ses-child" },
    { event: "tool.execute.after", sessionID: "ses-main", tool: "subagent", input: { agent: "developer" }, id: "call-6",
      result: { output: "working", exitCode: 0, metadata: { sessionID: "ses-child", status: "running" } } },
  ])
})

test("a note the bridge returns for a tool call is appended to that call's result", async () => {
  const { ctx, hooks } = host((id) => (id === "ses-child" ? "ses-main" : undefined))
  answer = () => ({ action: "allow", additional_context: "You have used 80% of your tool calls." })
  await plugin.setup(ctx)
  const event = { tool: "read", sessionID: "ses-child", id: "call-5", input: { path: "/w/a" }, status: "completed",
    result: { content: [{ type: "text", text: "file body" }] } }

  await hooks.get("tool.execute.after")!(event)

  expect(event.result.content).toEqual([
    { type: "text", text: "file body" }, { type: "text", text: "You have used 80% of your tool calls." },
  ])
})

test("a main session's dispatch is attested, gated and sent as written, and its child is started from the call", async () => {
  const { ctx, hooks, subagent, launched, synthetics } = host((id) => (id === "ses-child" ? "ses-main" : undefined))
  answer = (event) =>
    event.event === "identity.attest" ? { action: "allow", attestation: "tok" }
    : event.event === "subagent.start" ? { additional_context: "# Your Contract\ncontract_id: c1" }
    : { action: "allow" }
  await plugin.setup(ctx)
  const input = { agent: "developer", description: "d", prompt: "project=gaia do x" }

  const result = await subagent.execute(input, { sessionID: "ses-main", agent: "gaia-orchestrator", id: "call-9", progress: async () => {} })
  await hooks.get("session.prompt")!({ sessionID: "ses-child" })
  await hooks.get("session.prompt")!({ sessionID: "ses-child" })

  expect(result.metadata.sessionID).toBe("ses-child")
  expect(launched[0].input).toBe(input)
  expect(sent.map((event) => event.event)).toEqual(["identity.attest", "tool.execute.before", "subagent.start"])
  expect(sent[1]).toMatchObject({ tool: "subagent", id: "call-9", input, agent: "gaia-orchestrator",
    roleContext: { role: "gaia-orchestrator", attestation: "tok", issuer: "opencode-runtime" } })
  expect(sent[2]).toEqual({ event: "subagent.start", sessionID: "ses-child", callID: "call-9", agent: "developer" })
  expect(synthetics).toEqual([{ sessionID: "ses-child", text: "# Your Contract\ncontract_id: c1", description: "Gaia dispatch kernel" }])
})

test("a refused dispatch throws before the child exists, and a child of another session cannot be continued", async () => {
  const { ctx, subagent, launched } = host((id) => (id === "ses-other-child" ? "ses-other" : undefined))
  answer = (event) => (event.event === "tool.execute.before" ? { action: "deny", reason: "no project= token" } : { action: "allow" })
  await plugin.setup(ctx)
  const context = { sessionID: "ses-main", agent: "gaia-orchestrator", id: "call-1", progress: async () => {} }

  await expect(subagent.execute({ agent: "developer", prompt: "x" }, context)).rejects.toThrow("no project= token")
  await expect(subagent.execute({ agent: "developer", prompt: "x", sessionID: "ses-other-child" }, context)).rejects.toThrow(
    "is not a child of this session",
  )
  expect(launched).toEqual([])
})

test("a child's rejected close is repaired in the child, and a valid one tells its parent", async () => {
  const { ctx, hooks, synthetics } = host((id) => (id === "ses-child" ? "ses-main" : undefined), () => ({ agent: "developer" }))
  let valid = false
  answer = () => (valid ? { contract_valid: true, parent_line: "ses-child: state=COMPLETE" } : { contract_valid: false, repair_prompt: "finalize your contract" })
  await plugin.setup(ctx)
  const idle = hooks.get("session.experimental.idle")!

  await idle({ sessionID: "ses-child" })
  valid = true
  await idle({ sessionID: "ses-child" })

  expect(sent).toEqual([
    { event: "session.idle", sessionID: "ses-child", agent: "developer" },
    { event: "session.idle", sessionID: "ses-child", agent: "developer" },
  ])
  expect(synthetics).toEqual([
    { sessionID: "ses-child", text: "finalize your contract", description: "Gaia contract repair" },
    { sessionID: "ses-main", text: "ses-child: state=COMPLETE", description: "Gaia dispatch result" },
  ])
})

test("a forked session's message names the session it was forked from", async () => {
  const { ctx, hooks } = host(() => undefined, (id) => (id === "ses-fork" ? { fork: { sessionID: "ses-main" } } : {}))
  await plugin.setup(ctx)

  await hooks.get("session.prompt")!({ sessionID: "ses-fork" })

  expect(sent[0]).toMatchObject({ event: "chat.prompt", sessionID: "ses-fork", main: true, forkedFrom: "ses-main" })
})

test("the compaction tool compacts its main session once that session's turn ends", async () => {
  const { ctx, hooks, tools, compacted } = host()
  await plugin.setup(ctx)

  const result = await tools[0].execute({}, { sessionID: "ses-main" })
  await hooks.get("session.experimental.idle")!({ sessionID: "ses-main" })
  await Bun.sleep(1100)

  expect(result.content).toContain("gaia session resume-point set --session-id ses-main")
  expect(sent).toEqual([{ event: "session.idle", sessionID: "ses-main" }])
  expect(compacted).toEqual(["ses-main"])
})

test("a failed bridge call is reported, not thrown into the host", async () => {
  const { ctx, hooks } = host()
  answer = () => {
    throw new Error("bridge gone")
  }
  await plugin.setup(ctx)
  const written: string[] = []
  const write = process.stderr.write
  process.stderr.write = ((chunk: string) => {
    written.push(String(chunk))
    return true
  }) as typeof process.stderr.write
  try {
    await hooks.get("session.prompt")!({ sessionID: "ses-main" })
  } finally {
    process.stderr.write = write
  }

  expect(written.join("")).toContain("the prompt context failed for ses-main")
})
