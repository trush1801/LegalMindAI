/**
 * Incremental, spec-compliant Server-Sent Events (SSE) parser & stream reader.
 * Handles CRLF/LF delimiters, multi-line `data:` blocks, `event:` / `id:` / `retry:`
 * metadata, partial network chunks, comment heartbeats, and final buffered flush.
 */

export function createSSEParser(onEvent, onError) {
  let buffer = '';

  const dispatchFrame = (rawFrame) => {
    const normalized = rawFrame.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    const lines = normalized.split('\n');
    let eventName = 'message';
    let id = null;
    let retry = null;
    const dataLines = [];

    for (const line of lines) {
      if (!line || line.startsWith(':')) {
        // Blank line or SSE comment/heartbeat
        continue;
      }
      const colonIdx = line.indexOf(':');
      const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
      let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
      if (value.startsWith(' ')) value = value.slice(1);

      if (field === 'data') {
        dataLines.push(value);
      } else if (field === 'event') {
        eventName = value || 'message';
      } else if (field === 'id' && !value.includes('\0')) {
        id = value;
      } else if (field === 'retry' && /^\d+$/.test(value)) {
        retry = Number(value);
      }
    }

    if (!dataLines.length && eventName === 'message' && id === null && retry === null) {
      return;
    }

    const payload = {
      event: eventName,
      id,
      retry,
      data: dataLines.join('\n'),
    };

    try {
      onEvent(payload);
    } catch (err) {
      if (onError) onError(err, payload);
    }
  };

  return {
    push(chunk) {
      if (!chunk) return;
      buffer += chunk.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
      let boundary;
      while ((boundary = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        if (frame.trim()) {
          dispatchFrame(frame);
        }
      }
    },
    flush() {
      const trailing = buffer.trim();
      buffer = '';
      if (trailing) {
        dispatchFrame(trailing);
      }
    },
  };
}

export async function parseSSEStream(response, { signal, onEvent, onError } = {}) {
  if (!response?.body) {
    throw new Error('Readable SSE stream body is unavailable.');
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  const parser = createSSEParser(onEvent || (() => {}), onError);
  let lastEventId = null;

  const wrappedOnEvent = (evt) => {
    if (evt.id !== null) lastEventId = evt.id;
    if (onEvent) onEvent(evt);
  };
  const activeParser = createSSEParser(wrappedOnEvent, onError);
  // Ensure unused initial parser reference isn't kept
  void parser;

  try {
    while (!signal?.aborted) {
      const { value, done } = await reader.read();
      if (done) {
        activeParser.flush();
        break;
      }
      if (value) {
        activeParser.push(value);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }

  return { lastEventId };
}
