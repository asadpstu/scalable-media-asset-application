/** Incremental Server-Sent Events parser (fetch streams; EventSource cannot send Authorization). */
export interface SseMessage {
  id?: string;
  event?: string;
  data: string;
  retry?: number;
}

export class SseParser {
  private buffer = "";

  /** Feed a decoded chunk; returns the complete messages it finished. */
  push(chunk: string): SseMessage[] {
    this.buffer += chunk.replace(/\r\n?/g, "\n");
    const blocks = this.buffer.split("\n\n");
    this.buffer = blocks.pop() ?? "";
    const messages: SseMessage[] = [];
    for (const block of blocks) {
      const message: SseMessage = { data: "" };
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (!line || line.startsWith(":")) continue; // comment / keep-alive
        const colon = line.indexOf(":");
        const field = colon === -1 ? line : line.slice(0, colon);
        const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
        if (field === "data") data.push(value);
        else if (field === "id") message.id = value;
        else if (field === "event") message.event = value;
        else if (field === "retry" && /^\d+$/.test(value)) message.retry = Number(value);
      }
      if (data.length) {
        message.data = data.join("\n");
        messages.push(message);
      } else if (message.retry !== undefined) {
        messages.push(message);
      }
    }
    return messages;
  }
}
