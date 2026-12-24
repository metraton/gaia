import { fileURLToPath } from "node:url"

export type BridgeResponse = {
  action: "allow" | "ask" | "deny"
  reason?: string
  approval_id?: string
  presentable?: boolean
  updated_input?: Record<string, unknown>
  additional_context?: string
  birth?: string
  user_message?: string
  attestation?: string
  contract_valid?: boolean
  repair_prompt?: string
  parent_line?: string
  shell_env?: {
    session_id: string; root_session_id?: string; call_id: string; agent_type: string; turn?: string; tmpdir?: string; bin?: string
  }
  form?: SignatureForm
  detailsForm?: SignatureForm
  requesterSessionID?: string
  reply?: "once" | "reject" | "details"
  notice?: string
}

export type SignatureForm = { title: string; fields: unknown[] }

const bridgePath = fileURLToPath(new URL("./bridge.py", import.meta.url))

let python: string[] | undefined

/**
 * The first working Python 3 among python3, python and `py -3`, probed once.
 * Same order and probe as hooks/launch.sh: the python.org Windows installer
 * ships no python3, and Windows' App Execution Alias answers to it anyway.
 */
function pythonCommand(): string[] {
  if (python) return python
  for (const candidate of [["python3"], ["python"], ["py", "-3"]]) {
    if (!Bun.which(candidate[0])) continue
    const probe = Bun.spawnSync([...candidate, "-c", "import sys; sys.exit(sys.version_info[0] != 3)"])
    if (probe.exitCode === 0) return (python = candidate)
  }
  throw new Error("Gaia needs Python 3 on PATH (tried python3, python, py -3)")
}

/** Send one host event to opencode/bridge.py from *cwd* and return its verdict; throws when the bridge gives none. */
export async function bridge(event: Record<string, unknown>, cwd: string | undefined): Promise<BridgeResponse> {
  const child = Bun.spawn([...pythonCommand(), bridgePath, "--shell-env-v1"], {
    cwd,
    env: { ...process.env, GAIA_HOST: "opencode", PYTHONUTF8: "1" },
    stdin: "pipe",
    stdout: "pipe",
    stderr: "pipe",
  })
  child.stdin.write(JSON.stringify(event))
  child.stdin.end()
  const [code, output] = await Promise.all([child.exited, new Response(child.stdout).text()])
  if (code !== 0) throw new Error("Gaia policy bridge exited without a response")
  return JSON.parse(output) as BridgeResponse
}
