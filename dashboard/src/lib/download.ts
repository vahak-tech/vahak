export function downloadBlob(name: string, blob: Blob) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Hands the person a file made in the browser. Nothing is sent anywhere. */
export function download(name: string, text: string, type: string) {
  downloadBlob(name, new Blob([text], { type }));
}

const cell = (value: unknown) => {
  let text = value == null ? "" : String(value);
  // A spreadsheet runs a cell that starts like a formula, so mark such text as plain.
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\n\r]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
};

export function toCsv(columns: string[], rows: unknown[][]): string {
  return [columns, ...rows].map((row) => row.map(cell).join(",")).join("\r\n") + "\r\n";
}
