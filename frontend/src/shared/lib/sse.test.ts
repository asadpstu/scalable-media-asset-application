import { SseParser } from "./sse";

describe("SseParser", () => {
  it("parses events split across chunks and ignores keep-alives", () => {
    const parser = new SseParser();
    expect(parser.push("retry: 3000\n\n: keep-alive\n\nid: 7\nevent: stage.progress\nda")).toEqual([{ data: "", retry: 3000 }]);
    expect(parser.push('ta: {"a":1}\n\n')).toEqual([{ id: "7", event: "stage.progress", data: '{"a":1}' }]);
  });

  it("joins multi-line data and normalizes CRLF", () => {
    const parser = new SseParser();
    expect(parser.push("data: one\r\ndata: two\r\n\r\n")).toEqual([{ data: "one\ntwo" }]);
  });
});
