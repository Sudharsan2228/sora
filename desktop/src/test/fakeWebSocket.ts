export class FakeWebSocket {
  static instances: FakeWebSocket[] = [];

  static reset(): void {
    FakeWebSocket.instances = [];
  }

  static latest(): FakeWebSocket {
    const socket = FakeWebSocket.instances.at(-1);
    if (!socket) throw new Error("No FakeWebSocket has been created.");
    return socket;
  }

  readonly url: string;
  readyState = 0;
  sent: string[] = [];

  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(code = 1000): void {
    if (this.readyState === 3) return;
    this.readyState = 3;
    this.onclose?.({ code } as CloseEvent);
  }

  /** Test helper: simulate the server accepting the socket. */
  serverOpen(): void {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  /** Test helper: push one JSON frame from the server. */
  serverSend(event: unknown): void {
    this.onmessage?.({ data: JSON.stringify(event) } as MessageEvent);
  }

  /** Test helper: push an arbitrary (possibly malformed) frame. */
  serverSendRaw(data: string): void {
    this.onmessage?.({ data } as MessageEvent);
  }

  /** Test helper: simulate the server dropping the connection. */
  serverClose(code = 1006): void {
    this.readyState = 3;
    this.onclose?.({ code } as CloseEvent);
  }

  sentFrames(): unknown[] {
    return this.sent.map((frame) => JSON.parse(frame) as unknown);
  }
}
