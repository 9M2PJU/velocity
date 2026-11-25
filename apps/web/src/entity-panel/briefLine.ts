// The Intel panel's incident-brief empty line, kept apart from the panel so it
// can be tested without the globe.

/** The line shown when there is no incident to list. `failed` is the last
 *  refusal's status (null: no answer), undefined while nothing has failed. */
export function emptyBriefLine(
  haveBrief: boolean,
  failed: number | null | undefined,
): string {
  if (haveBrief) return "No cross-domain incidents.";
  if (failed === undefined) return "No cross-domain incidents (loading…).";
  return failed === null
    ? "Incident brief unavailable (no answer from the server)."
    : `Incident brief unavailable (HTTP ${failed}).`;
}
