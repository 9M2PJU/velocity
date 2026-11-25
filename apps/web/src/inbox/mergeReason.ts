// The identity resolver's merge-candidate reason codes (apps/api
// app/intel/resolve.py) as the sentence an operator reads in the inbox. The
// code itself is an internal enum and was shown raw ("multiple_canonicals").

const REASONS: Record<string, string> = {
  multiple_canonicals: "One ID is attached to two records",
  conflicting_imo: "The records carry different IMO numbers",
  conflicting_icao24: "The records carry different ICAO24 addresses",
};

export function mergeReasonText(reason: string): string {
  const known = REASONS[reason];
  if (known) return known;
  const words = reason.replace(/_/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Possible duplicate";
}
