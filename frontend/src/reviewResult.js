// Only a complete, internally consistent report may render a clean verdict.
export function reviewResult(data) {
  const files = data.files;
  if (!Array.isArray(files) || !files.every(f => f && typeof f.path === "string" && Array.isArray(f.findings))) {
    throw new Error("Review results are unavailable. Refresh after the dashboard and server have been updated.");
  }
  if (data.status === "completed") {
    const verified = data.coverage_verified === true
      && Number.isInteger(data.changed_files) && data.changed_files === files.length
      && new Set(files.map(f => f.path)).size === files.length
      && data.inspected_count === files.length && files.every(f => f.inspected === true && f.diff_fetched === true && f.investigation === "reviewed")
      && data.finding_count === files.reduce((n, f) => n + f.findings.length, 0);
    if (!verified) {
      return {...data, status: "incomplete", reason: "The server could not verify all changed files and review findings."};
    }
  }
  return data;
}
