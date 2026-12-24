import { AsyncLocalStorage } from "node:async_hooks"
import { randomUUID } from "node:crypto"
import { delimiter, isAbsolute } from "node:path"
import { bridge, type BridgeResponse, type SignatureForm } from "./bridge.ts"

const COMPACT_TOOL = "gaia_compact_when_idle"
const COMPACT_ATTEMPTS = 3
const SESSION_REMOVED = "session.deleted"
const ROLE_ISSUER = "opencode-runtime"
const SIGNATURE_PLACEHOLDER = /^(P-[0-9a-f]{32})( details)?$/
const HOST_REFUSAL_TAG = /^Permission\./

type McpCall = { server: string; tool: string }
type SessionInfo = { main: boolean; parentID?: string; agent?: string; forkedFrom?: string }
type Launch = { callID: string; agent: string }
type ShellCall = { sessionID: string; callID: string }
type Signature = {
  approvalID: string
  requesterSessionID: string
  presenterSessionID: string
  callID: string
  token: string
  detailsForm?: SignatureForm
}

/**
 * Gaia's OpenCode 2 entry. OpenCode loads the registered directory's index and
 * reads only its default export, which must carry an id and a setup function.
 */
export default {
  id: "gaia",
  async setup(ctx: any) {
    const directory = ctx?.location?.directory
    const workspace = typeof directory === "string" && isAbsolute(directory) ? directory : undefined
    const server = randomUUID()
    const sessions = new Map<string, SessionInfo>()
    const launches = new Map<string, Launch>()
    const compactRequested = new Set<string>()
    const undelivered = new Map<string, string>()
    const attestations = new Map<string, Promise<string>>()
    const shellCalls = new AsyncLocalStorage<ShellCall>()
    const shellEnvs = new Map<string, NonNullable<BridgeResponse["shell_env"]>>()
    const signatures = new Map<string, Signature>()
    const mcpCalls = new Map<string, McpCall>()
    const wrapped = new WeakSet<object>()

    function report(what: string, sessionID: unknown, error: unknown): void {
      process.stderr.write(`[gaia-opencode] ${what} failed for ${sessionID}: ${error}\n`)
    }

    async function info(sessionID: unknown): Promise<SessionInfo | undefined> {
      if (typeof sessionID !== "string" || !sessionID) return undefined
      if (!sessions.has(sessionID)) {
        const record = await ctx.session.get({ sessionID })
        sessions.set(sessionID, {
          main: !record?.parentID,
          parentID: record?.parentID,
          agent: record?.agent,
          forkedFrom: record?.fork?.sessionID,
        })
      }
      return sessions.get(sessionID)
    }

    async function isMain(sessionID: unknown): Promise<boolean> {
      return (await info(sessionID))?.main === true
    }

    /** The metadata rides along because a subagent result names its child session only there. */
    function resultOf(event: any): { output: string; exitCode: number; metadata: unknown } {
      const parts = Array.isArray(event?.result?.content) ? event.result.content : []
      const output = parts.map((part: any) => (typeof part?.text === "string" ? part.text : "")).join("")
      const metadata = event?.result?.metadata ?? {}
      const exit = metadata?.exit
      const error = typeof event?.error === "string" ? event.error
        : typeof event?.error?.message === "string" ? event.error.message : undefined
      return { output, exitCode: typeof exit === "number" ? exit : event?.status === "completed" ? 0 : 1, metadata, error }
    }

    /**
     * Throws, which denies the call, unless Gaia allows this dispatch. Only a main session's agent is
     * attested, so a child that reaches a subagent tool dispatches as an ordinary agent and is refused.
     */
    async function gateDispatch(input: any, context: any): Promise<void> {
      const sessionID = context?.sessionID
      const caller = await info(sessionID)
      const resumed = input?.sessionID
      if (typeof resumed === "string" && resumed && (await info(resumed))?.parentID !== sessionID) {
        throw new Error(`Gaia refused this subagent call: session ${resumed} is not a child of this session, so it cannot be continued from here.`)
      }
      const role = context?.agent
      const claim = caller?.main ? await roleContext(sessionID, role) : undefined
      const verdict = await bridge(
        { event: "tool.execute.before", tool: "subagent", sessionID, id: context?.id, input, agent: role, roleContext: claim, cwd: workspace },
        workspace,
      )
      if (verdict.action !== "allow") throw new Error(verdict.reason ?? "Gaia refused this subagent call")
    }

    /** A child's claim is granted by its parent's, so a child can never hold a claim of the control plane. */
    async function roleContext(sessionID: string, role: unknown): Promise<Record<string, unknown> | undefined> {
      if (typeof role !== "string" || !role) return undefined
      let pending = attestations.get(sessionID)
      if (!pending) {
        pending = attest(sessionID, role)
        attestations.set(sessionID, pending)
        pending.catch(() => attestations.delete(sessionID))
      }
      return { role, capabilities: [], issuer: ROLE_ISSUER, attestation: await pending, verified: true }
    }

    async function attest(sessionID: string, role: string): Promise<string> {
      const where = await info(sessionID)
      let parentAttestation: string | undefined
      if (where && !where.main) {
        // OpenCode's record of a root session names no agent; the parent's claim comes from the call that dispatched this child.
        const known = where.parentID ? attestations.get(where.parentID) : undefined
        const parent = known ? { attestation: await known }
          : where.parentID ? await roleContext(where.parentID, (await info(where.parentID))?.agent) : undefined
        parentAttestation = parent?.attestation as string | undefined
        if (!parentAttestation) throw new Error(`Gaia could not attest session ${sessionID}: its parent session presents no identity`)
      }
      const claim = await bridge({ event: "identity.attest", sessionID, role, issuer: ROLE_ISSUER, parentAttestation }, workspace)
      if (claim.action !== "allow" || !claim.attestation) throw new Error(claim.reason ?? "Gaia could not attest this session")
      return claim.attestation
    }

    async function rootOf(sessionID: string): Promise<string> {
      let current = sessionID
      for (let where = await info(current); where?.parentID; where = await info(current)) current = where.parentID
      return current
    }

    /**
     * The MCP server and tool behind a call, or undefined unless one registry entry carries the namespace of
     * one listed server and the JSON Schema an MCP server sends; the shape of the id never decides it.
     */
    async function mcpCall(id: string): Promise<McpCall | undefined> {
      // The host joins namespace and name with "_", so an id without one has no namespace to look up.
      if (!id.includes("_")) return undefined
      const entries = (await ctx.tool.list()).filter((entry: any) => entry?.id === id)
      const entry = entries[0]
      const namespace = entry?.options?.namespace
      if (entries.length !== 1 || !namespace || typeof entry.name !== "string" || typeof entry.input !== "object") return undefined
      const listed = (await ctx.mcp.list())?.data
      const servers = (Array.isArray(listed) ? listed : []).filter(
        (server: any) => String(server?.name).replace(/[^a-zA-Z0-9_-]/g, "_") === namespace,
      )
      return servers.length === 1 ? { server: namespace, tool: entry.name } : undefined
    }

    async function gateTool(event: any, mcp?: McpCall): Promise<void> {
      const sessionID = event?.sessionID
      const tool = String(event?.tool ?? "")
      const where = await info(sessionID)
      if (!where) throw new Error(`Gaia refused this ${tool} call: its session is unknown to the host`)
      if (tool === "question" && where.main) {
        const asked = signaturePlaceholders(event?.input)
        if (asked.length) return await presentSignatures(sessionID, String(event?.id ?? ""), asked)
      }
      const verdict = await bridge(
        {
          event: "tool.execute.before", tool, input: event?.input, sessionID, id: event?.id, agent: event?.agent,
          agentID: where.main ? undefined : sessionID, roleContext: await roleContext(sessionID, event?.agent),
          codemode: event?.codemode === true, rootSessionID: await rootOf(sessionID), cwd: workspace, ...(mcp && { mcp }),
        },
        workspace,
      )
      if (verdict.action !== "allow") throw new Error(verdict.reason ?? `Gaia refused this ${tool} call`)
      if (mcp) mcpCalls.set(`${sessionID}:${event?.id}`, mcp)
      if (verdict.shell_env) shellEnvs.set(`${sessionID}:${event?.id}`, verdict.shell_env)
    }

    function signaturePlaceholders(input: any): { approvalID: string; details: boolean }[] {
      const questions = Array.isArray(input?.questions) ? input.questions : []
      return questions.flatMap((question: any) => {
        const match = typeof question?.question === "string" ? SIGNATURE_PLACEHOLDER.exec(question.question.trim()) : null
        return match ? [{ approvalID: match[1], details: Boolean(match[2]) }] : []
      })
    }

    async function presentSignatures(sessionID: string, callID: string, asked: { approvalID: string; details: boolean }[]): Promise<never> {
      const opened: string[] = []
      for (const { approvalID, details } of asked) {
        const token = randomUUID()
        const shown = await bridge({ event: "signature.present", sessionID, callID, approvalID, token }, workspace)
        if (shown.action !== "allow" || !shown.form || !shown.requesterSessionID) {
          throw new Error(shown.reason ?? `Gaia could not present ${approvalID}`)
        }
        const signature = {
          approvalID, requesterSessionID: shown.requesterSessionID, presenterSessionID: sessionID, callID, token,
          detailsForm: shown.detailsForm,
        }
        await openForm(signature, details && shown.detailsForm ? shown.detailsForm : shown.form)
        opened.push(approvalID)
      }
      throw new Error(
        `Gaia opened its own signature form for ${opened.join(", ")} in this session, so this question does not run. ` +
          "End your turn: the user answers the form, and Gaia tells you here what was decided.",
      )
    }

    async function openForm(signature: Signature, form: SignatureForm): Promise<void> {
      const created = await ctx.session.form.create({
        sessionID: signature.presenterSessionID, title: form.title, metadata: { source: "gaia", approvalID: signature.approvalID }, fields: form.fields,
      })
      if (typeof created?.id !== "string") throw new Error(`OpenCode did not open the form for ${signature.approvalID}`)
      signatures.set(created.id, signature)
    }

    async function settleSignature(type: string, data: any): Promise<void> {
      const signature = signatures.get(data?.id)
      if (!signature) return
      signatures.delete(data.id)
      if (type === "form.cancelled") {
        return synthetic(signature.presenterSessionID, `Gaia: the signature form for ${signature.approvalID} was closed unanswered; nothing was granted.`, "Gaia signature")
      }
      const decided = await bridge({ event: "signature.decide", ...signature, detailsForm: undefined, answer: data?.answer }, workspace)
      if (decided.action === "allow" && decided.reply === "details" && signature.detailsForm) {
        return openForm(signature, signature.detailsForm)
      }
      await synthetic(signature.presenterSessionID, decided.action === "allow" ? decided.notice : decided.reason, "Gaia signature")
    }

    async function startChild(sessionID: string, prompt: any): Promise<void> {
      const launch = launches.get(sessionID)
      if (!launch) return
      launches.delete(sessionID)
      const answer = await bridge({ event: "subagent.start", sessionID, callID: launch.callID, agent: launch.agent }, workspace)
      const skills = Array.isArray(answer.skills) ? answer.skills.filter((id: unknown) => typeof id === "string") : []
      if (prompt && skills.length) prompt.skills = [...(prompt.skills ?? []), ...skills.map((id: string) => ({ id }))]
      await synthetic(sessionID, answer.additional_context, "Gaia dispatch kernel")
    }

    async function closeChild(sessionID: string, child: SessionInfo): Promise<void> {
      const answer = await bridge({ event: "session.idle", sessionID, agent: child.agent }, workspace)
      if (answer.contract_valid === false) {
        await synthetic(sessionID, answer.repair_prompt, "Gaia contract repair")
      } else if (child.parentID) {
        await synthetic(child.parentID, answer.parent_line, "Gaia dispatch result")
      }
    }

    async function synthetic(sessionID: string, text: unknown, description: string): Promise<void> {
      if (typeof text === "string" && text.trim()) await ctx.session.synthetic({ sessionID, text, description })
    }

    async function compactWhenIdle(sessionID: string): Promise<void> {
      for (let attempt = 1; attempt <= COMPACT_ATTEMPTS; attempt++) {
        await Bun.sleep(1000 * attempt)
        try {
          await ctx.session.compact({ sessionID })
          return
        } catch (error) {
          if (attempt === COMPACT_ATTEMPTS) {
            undelivered.set(sessionID, `Gaia could not start the compaction: ${error}. Type /compact to compact the session.`)
          }
        }
      }
    }

    await ctx.session.hook("prompt", async (event: any) => {
      const sessionID = event?.sessionID
      try {
        const where = await info(sessionID)
        if (!where) return
        if (!where.main) return await startChild(sessionID, event?.prompt)
        const answer = await bridge({ event: "chat.prompt", sessionID, main: true, server, forkedFrom: where.forkedFrom }, workspace)
        await synthetic(sessionID, answer.birth, "Gaia session context")
        const lines = [undelivered.get(sessionID), answer.additional_context].filter(Boolean).join("\n")
        undelivered.delete(sessionID)
        await synthetic(sessionID, lines, "Gaia notices")
      } catch (error) {
        report("the prompt context", sessionID, error)
      }
    })

    await ctx.session.hook("compaction", async (event: any) => {
      const sessionID = event?.sessionID
      try {
        const main = await isMain(sessionID)
        const answer = await bridge({ event: "session.compacting", sessionID, main, agent: event?.agent }, workspace)
        const context = answer.updated_input?.context
        for (const text of Array.isArray(context) ? context : []) {
          event.system.push(typeof event.system[0] === "string" ? text : { type: "text", text })
        }
      } catch (error) {
        report("the compaction context", sessionID, error)
      }
    })

    await ctx.session.hook("experimental.idle", async (event: any) => {
      const sessionID = event?.sessionID
      try {
        const where = await info(sessionID)
        if (!where) return
        if (!where.main) return await closeChild(sessionID, where)
        await bridge({ event: "session.idle", sessionID }, workspace)
      } catch (error) {
        report("the turn end", sessionID, error)
      }
      if (compactRequested.delete(sessionID)) void compactWhenIdle(sessionID)
    })

    await ctx.tool.hook("execute.before", async (event: any) => {
      if (event?.tool === "subagent") return
      const mcp = await mcpCall(String(event?.tool ?? ""))
      if (event?.tool === COMPACT_TOOL && !mcp) return
      await gateTool(event, mcp)
    })

    /** Only the environment is set here: the command and its folder are the host's, as sent (D359). */
    await ctx.shell.hook("create.before", async (event: any) => {
      const call = shellCalls.getStore()
      if (!call) return
      const delivered = shellEnvs.get(`${call.sessionID}:${call.callID}`)
      shellEnvs.delete(`${call.sessionID}:${call.callID}`)
      if (!delivered) throw new Error("Gaia has no verdict for this shell, so it does not start")
      const env = event.env
      env.PATH = [delivered.bin, env.PATH ?? process.env.PATH].filter(Boolean).join(delimiter)
      env.GAIA_HOST_SESSION_ID = call.sessionID
      if (delivered.root_session_id) env.GAIA_HOST_ROOT_SESSION_ID = delivered.root_session_id
      if (delivered.tmpdir) env.TMPDIR = delivered.tmpdir
      if (delivered.turn) {
        env.GAIA_DISPATCH_AGENT = delivered.agent_type
        env.GAIA_DISPATCH_TURN = delivered.turn
      }
    })

    await ctx.tool.hook("execute.after", async (event: any) => {
      const sessionID = event?.sessionID
      shellEnvs.delete(`${sessionID}:${event?.id}`)
      const mcp = mcpCalls.get(`${sessionID}:${event?.id}`)
      mcpCalls.delete(`${sessionID}:${event?.id}`)
      try {
        const where = await info(sessionID)
        if (!where || (where.main && !["skill", "subagent", "shell", "patch"].includes(event?.tool))) return
        const child = where.main ? {} : { agent: where.agent, agentID: sessionID }
        const result = resultOf(event)
        // The nested tag is the host's; the message beside it can be the MCP server's own words.
        const outcome = mcp ? { mcp, result: { ...result, refusedByHost: HOST_REFUSAL_TAG.test(event?.error?.error?._tag ?? "") } } : { result }
        const answer = await bridge(
          { event: "tool.execute.after", sessionID, tool: event.tool, input: event.input, id: event.id, ...outcome, ...child },
          workspace,
        )
        const text = answer.additional_context
        if (typeof text === "string" && text.trim() && Array.isArray(event?.result?.content)) {
          event.result.content.push({ type: "text", text })
        }
      } catch (error) {
        report(`the ${event?.tool} result record`, sessionID, error)
      }
    })

    await ctx.tool.transform((editor: any) => {
      // The shell hook carries no call id, so the call is named by the execute it runs inside.
      editor.update("shell", (tool: any) => {
        if (wrapped.has(tool)) return
        wrapped.add(tool)
        const execute = tool.execute
        tool.execute = (input: any, context: any) =>
          shellCalls.run({ sessionID: context?.sessionID, callID: context?.id }, () => execute(input, context))
      })
      editor.update("subagent", (tool: any) => {
        const execute = tool.execute
        tool.execute = async (input: any, context: any) => {
          await gateDispatch(input, context)
          const progress = async (data: any) => {
            if (typeof data?.sessionID === "string") launches.set(data.sessionID, { callID: context.id, agent: String(input?.agent ?? "") })
            return context.progress(data)
          }
          return execute(input, { ...context, progress })
        }
      })
      editor.add({
        name: COMPACT_TOOL,
        description:
          "Schedule a compaction of this session for when the current turn ends. Call it once, write the resume point it names, then end the turn; a refusal by the host is reported.",
        input: { type: "object", properties: {} },
        execute: async (_input: unknown, context: any) => {
          const sessionID = context?.sessionID
          if (!(await isMain(sessionID))) {
            return { content: "Compaction was not requested: only the main session can be compacted this way." }
          }
          compactRequested.add(sessionID)
          return {
            content:
              `Compaction of session ${sessionID} is scheduled for when this turn ends; if the host refuses it, ` +
              "the refusal will be reported and the user must type /compact. Before ending the turn, record the resume point: " +
              `gaia session resume-point set --session-id ${sessionID} --text "<where the work stands and what comes next>" --caller main`,
          }
        },
      })
    })

    const controller = new AbortController()
    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
          if (event?.type === "form.replied" || event?.type === "form.cancelled") {
            await settleSignature(event.type, event?.data).catch((error) => report("the signature answer", event?.data?.sessionID, error))
            continue
          }
          if (event?.type !== SESSION_REMOVED) continue
          const sessionID = event?.data?.sessionID ?? event?.data?.info?.id
          if (typeof sessionID !== "string") continue
          sessions.delete(sessionID)
          launches.delete(sessionID)
          await bridge({ event: SESSION_REMOVED, sessionID }, workspace).catch((error) =>
            report("the session removal", sessionID, error),
          )
        }
      } catch (error) {
        if (!controller.signal.aborted) report("the event stream", "every session", error)
      }
    })()

    return () => {
      controller.abort()
      sessions.clear()
      launches.clear()
      attestations.clear()
      shellEnvs.clear()
      signatures.clear()
      mcpCalls.clear()
    }
  },
}
