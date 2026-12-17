import { isAbsolute } from "node:path"
import { bridge } from "./bridge.ts"

/**
 * Gaia's OpenCode 2 entry. OpenCode loads the registered directory's index and
 * reads only its default export, which must carry an id and a setup function.
 */
export default {
  id: "gaia",
  async setup(ctx: any) {
    const directory = ctx?.location?.directory
    const workspace = typeof directory === "string" && isAbsolute(directory) ? directory : undefined
    const started = new Set<string>()
    await ctx.session.hook("prompt", async (event: any) => {
      const sessionID = event?.sessionID
      if (typeof sessionID !== "string" || started.has(sessionID)) return
      started.add(sessionID)
      try {
        const session = await ctx.session.get({ sessionID })
        if (session?.parentID) return
        await bridge({ event: "chat.message", sessionID }, workspace)
      } catch (error) {
        process.stderr.write(`[gaia-opencode] session start was not recorded for ${sessionID}: ${error}\n`)
      }
    })
    return () => started.clear()
  },
}
