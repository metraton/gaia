import { appendFileSync } from "node:fs"

const LOG = "__LOG__"

function mark(kind: string, data: unknown): void {
  const seen = new WeakSet()
  const text = JSON.stringify({ kind, data }, (_key, value) => {
    if (typeof value === "function") return `[function ${value.name}]`
    if (value && typeof value === "object") {
      if (seen.has(value)) return "[seen]"
      seen.add(value)
    }
    return value
  })
  appendFileSync(LOG, text + "\n")
}

export default {
  id: "gaia-mcp-probe",
  async setup(ctx: any) {
    mark("setup", { ctx: Object.fromEntries(Object.keys(ctx).map((key) => [key, Object.keys(ctx[key] ?? {})])) })
    mark("mcp.list at setup", await ctx.mcp.list())
    await ctx.tool.hook("execute.before", async (event: any) => {
      mark("tool.execute.before", { ...event })
      mark("mcp.list", await ctx.mcp.list())
      mark("tool.list", (await ctx.tool.list()).filter((tool: any) => tool?.options?.namespace || tool?.id !== tool?.name))
    })
    await ctx.tool.hook("execute.after", async (event: any) => mark("tool.execute.after", { ...event }))
    await ctx.tool.transform((editor: any) => {
      mark("editor", { keys: Object.keys(editor), listed: typeof editor.list === "function" ? editor.list() : undefined })
      for (const name of ["tracker_delete_issue", "shell"]) {
        editor.update(name, (tool: any) => mark("editor.tool", { name, tool }))
      }
    })
  },
}
