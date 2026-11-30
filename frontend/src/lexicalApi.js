export const corpora = {
  A: "Original code",
  B: "Code without comments",
  C: "AI summaries",
  D: "Code + AI summaries",
  Full: "All fields",
};
export const fieldLabels = {
  path: "File path",
  symbol: "Symbol",
  identifiers: "Identifiers",
  original: "Original code",
  cleaned: "Code without comments",
  description: "Description",
  keywords: "Keywords",
};
export async function lexicalRequest(url, body, signal) {
  const response = await fetch(
    url,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Tortoise": "1" },
          body: JSON.stringify(body),
          signal,
        }
      : { signal },
  );
  const data = await response.json();
  if (!response.ok)
    throw Error(data.error || "Could not complete the request.");
  return data;
}
