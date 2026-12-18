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
function host(parentOf: (sessionID: string) => string | undefined = () => undefined) {
  sent.length = 0
  answer = () => ({ action: "allow" })
  const hooks = new Map<string, (event: any) => Promise<void>>()
  const tools: any[] = []
  const synthetics: any[] = []
  const compacted: string[] = []
  const lookups: string[] = []
  const hook = (namespace: string) => async (name: string, handler: (event: any) => Promise<void>) => {
    hooks.set(`${namespace}.${name}`, handler)
  }
  const ctx = {
    location: { directory: "/workspace" },
    session: {
      hook: hook("session"),
      get: async ({ sessionID }: { sessionID: string }) => {
        lookups.push(sessionID)
        return { id: sessionID, parentID: parentOf(sessionID) }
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
      transform: async (edit: (editor: any) => void) => edit({ add: (tool: any) => tools.push(tool) }),
    },
    event: { subscribe: async function* () {} },
  }
  return { ctx, hooks, tools, synthetics, compacted, lookups }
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

test("only a main session's skill load is recorded, without the skill's content", async () => {
  const { ctx, hooks } = host((id) => (id === "ses-child" ? "ses-main" : undefined))
  await plugin.setup(ctx)
  const after = hooks.get("tool.execute.after")!

  await after({ tool: "skill", sessionID: "ses-main", id: "call-1", input: { id: "human-register" }, status: "completed", result: { content: "body" } })
  await after({ tool: "skill", sessionID: "ses-child", id: "call-2", input: { id: "memory" }, status: "completed" })
  await after({ tool: "shell", sessionID: "ses-main", id: "call-3", input: { command: "ls" }, status: "completed" })

  expect(sent).toEqual([{
    event: "tool.execute.after", sessionID: "ses-main", tool: "skill", input: { id: "human-register" }, id: "call-1",
    result: { output: "", exitCode: 0 },
  }])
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
