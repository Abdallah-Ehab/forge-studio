/** What the user asks for. `forge_tools/assess.py` has the same words for the MCP prompt; a test compares them. */
export function assessRequest(projectId?: string): string {
  const where = projectId ? ` in the Forge project \`${projectId}\`` : ''
  return `Assess my circuit draft${where}. First read the playbook page \`assessment\` with playbook_read. Then use ` +
    'bench_open, bench_compare and bench_simulate, and tell me what is good, what is wrong, what is dangerous ' +
    'and what you would change. Don\'t change my draft, and don\'t make it the design.'
}
