import { expect, test } from "bun:test"
import plugin from "../../opencode/index.ts"

// A stand-in for the OpenCode 2 plugin context: it records the hooks setup
// registers and the sessions the prompt hook looks up.
function host(session: (sessionID: string) => Promise<any>) {
  const hooks = new Map<string, (event: any) => Promise<void>>()
  const lookups: string[] = []
  const ctx = {
    location: { directory: "/workspace" },
    session: {
      hook: async (name: string, handler: (event: any) => Promise<void>) => {
        hooks.set(name, handler)
      },
      get: async ({ sessionID }: { sessionID: string }) => {
        lookups.push(sessionID)
        return session(sessionID)
      },
    },
  }
  return { ctx, hooks, lookups }
}

test("the default export is the gaia plugin OpenCode 2 loads", () => {
  expect(plugin.id).toBe("gaia")
  expect(typeof plugin.setup).toBe("function")
})

test("setup registers only the prompt hook and returns its cleanup", async () => {
  const { ctx, hooks } = host(async () => ({ parentID: "ses-parent" }))

  const cleanup = await plugin.setup(ctx)

  expect([...hooks.keys()]).toEqual(["prompt"])
  expect(typeof cleanup).toBe("function")
})

test("a child session is looked up once and never reaches the bridge", async () => {
  const { ctx, hooks, lookups } = host(async () => ({ parentID: "ses-parent" }))
  await plugin.setup(ctx)
  const prompt = hooks.get("prompt")!

  await prompt({ sessionID: "ses-child" })
  await prompt({ sessionID: "ses-child" })
  await prompt({})

  expect(lookups).toEqual(["ses-child"])
})

test("a failed session lookup is reported, not thrown into the host", async () => {
  const { ctx, hooks } = host(async () => {
    throw new Error("server gone")
  })
  await plugin.setup(ctx)
  const written: string[] = []
  const write = process.stderr.write
  process.stderr.write = ((chunk: string) => {
    written.push(String(chunk))
    return true
  }) as typeof process.stderr.write
  try {
    await hooks.get("prompt")!({ sessionID: "ses-main" })
  } finally {
    process.stderr.write = write
  }

  expect(written.join("")).toContain("session start was not recorded for ses-main")
})
