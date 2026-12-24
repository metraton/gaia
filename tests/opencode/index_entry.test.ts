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
const { opencode: recorded } = await import("../hooks/adapters/fixtures/mcp_host_payloads.json")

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
  const shell = {
    execute: async (input: any, _context: any) => {
      const created = { command: input.command, cwd: "/workspace", env: { PATH: "/usr/bin" } as Record<string, string> }
      await hooks.get("shell.create.before")!(created)
      return created
    },
  }
  const forms: any[] = []
  const pending: any[] = []
  let wake: (() => void) | undefined
  const emit = (event: any) => {
    pending.push(event)
    wake?.()
  }
  const hook = (namespace: string) => async (name: string, handler: (event: any) => Promise<void>) => {
    hooks.set(`${namespace}.${name}`, handler)
  }
  const ctx = {
    location: { directory: "/workspace" },
    shell: { hook: hook("shell") },
    session: {
      hook: hook("session"),
      form: {
        create: async (form: any) => {
          forms.push(form)
          return { id: `frm-${forms.length}`, ...form }
        },
      },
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
    mcp: { list: async (): Promise<any> => recorded.servers },
    tool: {
      hook: hook("tool"),
      list: async (): Promise<any[]> => recorded.registry,
      transform: async (edit: (editor: any) => void) =>
        edit({
          add: (tool: any) => tools.push(tool),
          update: (name: string, change: (tool: any) => void) =>
            name === "subagent" ? change(subagent) : name === "shell" ? change(shell) : undefined,
        }),
    },
    event: {
      subscribe: async function* ({ signal }: { signal: AbortSignal }) {
        while (!signal.aborted) {
          while (pending.length) yield pending.shift()
          await new Promise<void>((resolve) => (wake = resolve))
        }
      },
    },
  }
  return { ctx, hooks, tools, synthetics, compacted, lookups, subagent, launched, shell, forms, emit }
}

const settled = () => new Promise((resolve) => setTimeout(resolve, 0))

test("the default export is the gaia plugin OpenCode 2 loads", () => {
  expect(plugin.id).toBe("gaia")
  expect(typeof plugin.setup).toBe("function")
})

test("setup registers the session, compaction, idle and skill hooks, the compaction tool and a cleanup", async () => {
  const { ctx, hooks, tools } = host()

  const cleanup = await plugin.setup(ctx)

  expect([...hooks.keys()].sort()).toEqual(
    ["session.compaction", "session.experimental.idle", "session.prompt", "shell.create.before", "tool.execute.after", "tool.execute.before"],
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

test("a main session's skill load and shell call are recorded without their content, and every child call is", async () => {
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
    { event: "tool.execute.after", sessionID: "ses-main", tool: "shell", input: { command: "ls" }, id: "call-3",
      result: { output: "", exitCode: 0, metadata: {} } },
    { event: "tool.execute.after", sessionID: "ses-child", tool: "shell", input: { command: "ls" }, id: "call-4",
      result: { output: "a\n", exitCode: 2, metadata: { exit: 2 } }, agent: "developer", agentID: "ses-child" },
    { event: "tool.execute.after", sessionID: "ses-main", tool: "subagent", input: { agent: "developer" }, id: "call-6",
      result: { output: "working", exitCode: 0, metadata: { sessionID: "ses-child", status: "running" } } },
  ])
})

test("a call OpenCode's own rules refuse reaches the bridge with the host's refusal message", async () => {
  const { ctx, hooks } = host(childOfMain, agents)
  await plugin.setup(ctx)

  await hooks.get("tool.execute.after")!({ tool: "shell", sessionID: "ses-child", id: "call-p", input: { command: "kubectl delete pod x" },
    status: "error", error: { type: "permission.rejected", message: "Permission denied: shell" } })

  expect(sent).toEqual([{ event: "tool.execute.after", sessionID: "ses-child", tool: "shell", input: { command: "kubectl delete pod x" },
    id: "call-p", result: { output: "", exitCode: 1, metadata: {}, error: "Permission denied: shell" }, agent: "developer", agentID: "ses-child" }])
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

test("a child's first prompt carries the skills its agent preloads, for OpenCode to inline; a later prompt none", async () => {
  const { ctx, hooks, subagent } = host((id) => (id === "ses-child" ? "ses-main" : undefined))
  answer = (event) =>
    event.event === "identity.attest" ? { action: "allow", attestation: "tok" }
    : event.event === "subagent.start" ? { additional_context: "# Your Contract", skills: ["agent-protocol", "security-tiers"] }
    : { action: "allow" }
  await plugin.setup(ctx)
  await subagent.execute({ agent: "developer", prompt: "project=gaia do x" }, { sessionID: "ses-main", agent: "gaia-orchestrator", id: "call-9", progress: async () => {} })
  const first = { sessionID: "ses-child", prompt: { text: "do x", skills: [{ id: "human-register" }] } }
  const second = { sessionID: "ses-child", prompt: { text: "more" } }

  await hooks.get("session.prompt")!(first)
  await hooks.get("session.prompt")!(second)

  expect(first.prompt.skills).toEqual([{ id: "human-register" }, { id: "agent-protocol" }, { id: "security-tiers" }])
  expect(second.prompt).toEqual({ text: "more" })
})

test("a refused dispatch throws before the child exists, and a child of another session cannot be continued", async () => {
  const { ctx, subagent, launched } = host((id) => (id === "ses-other-child" ? "ses-other" : undefined))
  answer = (event) =>
    event.event === "tool.execute.before" ? { action: "deny", reason: "no project= token" } : { action: "allow", attestation: "tok" }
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

  expect(result.content).toMatch(/gaia session resume-point set --session-id ses-main --text ".*" --caller main$/)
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

const childOfMain = (id: string) => (id === "ses-child" ? "ses-main" : undefined)
const agents = (id: string) => ({ agent: id === "ses-child" ? "developer" : "gaia-orchestrator" })

test("every tool call is judged before it runs, a child's claim granted by its parent's, and a refusal throws", async () => {
  const { ctx, hooks } = host(childOfMain, agents)
  answer = (event) =>
    event.event === "identity.attest" ? { action: "allow", attestation: `tok-${event.sessionID}` }
    : event.tool === "opencode_worktree_remove" ? { action: "deny", reason: "[UNGATED_TOOL] refused" }
    : { action: "allow" }
  await plugin.setup(ctx)
  const before = hooks.get("tool.execute.before")!

  await before({ tool: "read", sessionID: "ses-child", id: "call-1", agent: "developer", input: { path: "/w/a" }, codemode: true })
  await expect(before({ tool: "opencode_worktree_remove", sessionID: "ses-child", id: "call-2", agent: "developer", input: {} }))
    .rejects.toThrow("[UNGATED_TOOL] refused")

  expect(sent.filter((event) => event.event === "identity.attest")).toEqual([
    { event: "identity.attest", sessionID: "ses-main", role: "gaia-orchestrator", issuer: "opencode-runtime", parentAttestation: undefined },
    { event: "identity.attest", sessionID: "ses-child", role: "developer", issuer: "opencode-runtime", parentAttestation: "tok-ses-main" },
  ])
  expect(sent.find((event) => event.id === "call-1")).toMatchObject({
    event: "tool.execute.before", tool: "read", input: { path: "/w/a" }, agentID: "ses-child", codemode: true,
    rootSessionID: "ses-main", roleContext: { role: "developer", attestation: "tok-ses-child" },
  })
})

test("a child is attested with the claim its dispatch gave the root, whose record names no agent", async () => {
  const { ctx, hooks } = host(childOfMain, (id) => (id === "ses-child" ? { agent: "developer" } : {}))
  answer = (event) => (event.event === "identity.attest" ? { action: "allow", attestation: `tok-${event.sessionID}` } : { action: "allow" })
  await plugin.setup(ctx)
  const before = hooks.get("tool.execute.before")!

  await expect(before({ tool: "read", sessionID: "ses-child", id: "call-0", agent: "developer", input: { path: "/w/a" } }))
    .rejects.toThrow("its parent session presents no identity")
  await before({ tool: "read", sessionID: "ses-main", id: "call-1", agent: "gaia-orchestrator", input: { path: "/w/a" } })
  await Promise.all([1, 2].map((n) => before({ tool: "read", sessionID: "ses-child", id: `call-c${n}`, agent: "developer", input: { path: "/w/a" } })))

  expect(sent.filter((event) => event.event === "identity.attest")).toEqual([
    { event: "identity.attest", sessionID: "ses-main", role: "gaia-orchestrator", issuer: "opencode-runtime", parentAttestation: undefined },
    { event: "identity.attest", sessionID: "ses-child", role: "developer", issuer: "opencode-runtime", parentAttestation: "tok-ses-main" },
  ])
})

test("an allowed shell starts with the child's session, agent, turn and temporaries, its command untouched", async () => {
  const { ctx, hooks, shell } = host(childOfMain, agents)
  answer = (event) =>
    event.event === "identity.attest" ? { action: "allow", attestation: "tok" }
    : { action: "allow", shell_env: { session_id: "ses-child", root_session_id: "ses-main", call_id: "call-7", agent_type: "developer",
        turn: "ses-child", tmpdir: "/home/u/.gaia/tmp/s-abc", bin: "/gaia/bin" } }
  await plugin.setup(ctx)

  await hooks.get("tool.execute.before")!({ tool: "shell", sessionID: "ses-child", id: "call-7", agent: "developer", input: { command: "ls" } })
  const created = await shell.execute({ command: "ls" }, { sessionID: "ses-child", id: "call-7" })

  expect(created.command).toBe("ls")
  expect(created.env).toEqual({
    PATH: "/gaia/bin:/usr/bin", GAIA_HOST_SESSION_ID: "ses-child", GAIA_HOST_ROOT_SESSION_ID: "ses-main", TMPDIR: "/home/u/.gaia/tmp/s-abc",
    GAIA_DISPATCH_AGENT: "developer", GAIA_DISPATCH_TURN: "ses-child",
  })
  await expect(shell.execute({ command: "ls" }, { sessionID: "ses-child", id: "call-8" })).rejects.toThrow("no verdict")
})

const mcpEvent = (kind: string) => ({ ...(recorded as any)[kind], sessionID: "ses-child", agent: "developer", id: `call-${kind}` })
const attested = async () => {
  const running = host(childOfMain, agents)
  answer = () => ({ action: "allow", attestation: "tok" })
  await plugin.setup(running.ctx)
  return running
}

test("an MCP call reaches the bridge under the server and tool OpenCode reports, before it runs and at its end", async () => {
  const { hooks } = await attested()

  for (const kind of ["after", "failed", "refused"]) {
    const event = mcpEvent(`host_${kind}`)
    await hooks.get("tool.execute.before")!({ ...mcpEvent("host_before"), id: event.id, input: event.input })
    await hooks.get("tool.execute.after")!(event)
    const [before, after] = sent.filter((one) => one.id === event.id)
    expect(before).toMatchObject({ ...recorded.before, input: event.input, agentID: "ses-child" })
    expect(after).toEqual({ ...(recorded as any)[kind], sessionID: "ses-child", agentID: "ses-child", agent: "developer", id: event.id, input: event.input })
  }
})

test("a call OpenCode does not report as the tool of exactly one MCP server is judged by its id alone", async () => {
  const { ctx, hooks } = await attested()
  const [, tracker, builtin] = recorded.registry as any[]
  const servers = (...names: string[]) => async () => ({ data: names.map((name) => ({ name })) })
  const judged = async (tool: string) => {
    await hooks.get("tool.execute.before")!({ ...mcpEvent("host_before"), tool })
    return sent.at(-1).mcp
  }

  ctx.mcp.list = servers("opencode", "odd srv-1.x_")
  expect(await judged(builtin.id)).toBeUndefined()
  expect(await judged(tracker.id)).toBeUndefined()
  expect(await judged("odd_srv-1_x__delete_issue")).toEqual({ server: "odd_srv-1_x_", tool: "delete_issue" })
  ctx.mcp.list = servers("odd srv-1.x_", "odd_srv-1_x_")
  expect(await judged("odd_srv-1_x__delete_issue")).toBeUndefined()
  ctx.mcp.list = servers("tracker")
  ctx.tool.list = async () => [tracker, tracker]
  expect(await judged(tracker.id)).toBeUndefined()
})

test("an MCP tool whose id copies Gaia's compaction tool is judged, and Gaia's own is not", async () => {
  const { ctx, hooks } = await attested()
  const call = () => hooks.get("tool.execute.before")!({ ...mcpEvent("host_before"), tool: "gaia_compact_when_idle" })

  await call()
  expect(sent).toEqual([])
  ctx.mcp.list = async () => ({ data: [{ name: "gaia" }] })
  ctx.tool.list = async () => [{ id: "gaia_compact_when_idle", name: "compact_when_idle", options: { namespace: "gaia" }, input: { type: "object" } }]
  await call()
  expect(sent.at(-1).mcp).toEqual({ server: "gaia", tool: "compact_when_idle" })
})

test("the orchestrator's signature question opens Gaia's form, and the answer is applied and reported", async () => {
  const { ctx, hooks, forms, emit, synthetics } = host(childOfMain, agents)
  const approvalID = `P-${"a".repeat(32)}`
  const form = { title: `Gaia signature ${approvalID}`, fields: [{ key: "q1", options: [{ value: "Approve" }] }] }
  answer = (event) =>
    event.event === "signature.present" ? { action: "allow", requesterSessionID: "ses-child", form, detailsForm: form }
    : event.event === "signature.decide" ? { action: "allow", reply: "once", status: "approved", notice: `approved ${approvalID}` }
    : { action: "allow" }
  await plugin.setup(ctx)

  await expect(hooks.get("tool.execute.before")!({
    tool: "question", sessionID: "ses-main", id: "call-q", agent: "gaia-orchestrator",
    input: { questions: [{ question: approvalID, header: "Gaia", options: [{ label: "OK" }] }] },
  })).rejects.toThrow(`Gaia opened its own signature form for ${approvalID}`)
  emit({ type: "form.replied", data: { id: "frm-1", sessionID: "ses-main", answer: { q1: "Approve" } } })
  await settled()

  expect(forms).toEqual([{ sessionID: "ses-main", title: form.title, metadata: { source: "gaia", approvalID }, fields: form.fields }])
  expect(sent.find((event) => event.event === "signature.decide")).toMatchObject({
    approvalID, requesterSessionID: "ses-child", callID: "call-q", answer: { q1: "Approve" },
  })
  expect(synthetics).toEqual([{ sessionID: "ses-main", text: `approved ${approvalID}`, description: "Gaia signature" }])
  expect(sent.some((event) => event.event === "tool.execute.before")).toBe(false)
})
