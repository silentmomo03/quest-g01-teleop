package local.questg1.launcher;

import java.nio.charset.StandardCharsets;

/** Inactivity deadline for one launcher connection. A live control stream may outlast it. */
final class RelayActivity {
    static final long IDLE_MS = 30L * 60 * 1000;
    private long lastUse;

    RelayActivity(long now) { lastUse = now; }

    synchronized void used(long now) { lastUse = Math.max(lastUse, now); }

    synchronized long remaining(long now) {
        return Math.max(0L, IDLE_MS - (now - lastUse));
    }

    /** Observe the relayed bytes without decoding, storing or changing operator input. */
    static final class WebSocketStream {
        private static final byte[] UPGRADE = "HTTP/1.1 101 ".getBytes(StandardCharsets.US_ASCII);
        private int responsePrefix;
        private volatile boolean upgraded;
        private boolean httpRequest = true;
        private int httpTail;
        private final byte[] header = new byte[14];
        private int headerBytes;
        private int headerSize = 2;
        private long remaining;
        private boolean dataFrame;
        private boolean disabled;

        // Single downstream thread, called before the handshake bytes reach the browser.
        void fromReceiver(byte[] bytes, int size) {
            if (responsePrefix < 0 || upgraded) return;
            for (int i = 0; i < size; i++) {
                if (bytes[i] != UPGRADE[responsePrefix]) { responsePrefix = -1; return; }
                if (++responsePrefix == UPGRADE.length) { upgraded = true; return; }
            }
        }

        // Single upstream thread, called only after the write to the pinned TLS receiver succeeds.
        // A browser's idle WebSocket pong / close is a control frame and does not extend the lease.
        boolean forwardedToReceiver(byte[] bytes, int size) {
            boolean activity = false;
            int pos = 0;
            while (pos < size && !disabled) {
                if (httpRequest) {
                    httpTail = (httpTail << 8) | (bytes[pos++] & 255);
                    if (httpTail == 0x0d0a0d0a) httpRequest = false;
                } else if (remaining > 0) {
                    int consumed = (int)Math.min(remaining, size - pos);
                    remaining -= consumed;
                    pos += consumed;
                    if (remaining == 0 && dataFrame && upgraded) activity = true;
                } else {
                    header[headerBytes++] = bytes[pos++];
                    if (headerBytes == 2) {
                        // Ordinary HTTP traffic after the request never starts a WS lease.
                        if (!upgraded || (header[1] & 0x80) == 0) { disabled = true; break; }
                        int marker = header[1] & 127;
                        headerSize = 6 + (marker == 126 ? 2 : marker == 127 ? 8 : 0);
                    }
                    if (headerBytes == headerSize) {
                        int marker = header[1] & 127;
                        long length = marker;
                        if (marker >= 126) {
                            length = 0;
                            for (int j = 2; j < headerSize - 4; j++) {
                                if (length > (Long.MAX_VALUE >>> 8)) { disabled = true; break; }
                                length = (length << 8) | (header[j] & 255);
                            }
                        }
                        int opcode = header[0] & 15;
                        dataFrame = opcode == 1 || opcode == 2;
                        remaining = length;
                        headerBytes = 0;
                        headerSize = 2;
                    }
                }
            }
            return activity;
        }
    }
}
