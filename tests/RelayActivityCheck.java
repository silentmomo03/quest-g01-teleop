package local.questg1.launcher;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;

/** JDK-only regression exercise using a fake monotonic clock and a fragmented TLS byte stream. */
public final class RelayActivityCheck {
    private static byte[] ascii(String value) {
        return value.getBytes(StandardCharsets.US_ASCII);
    }

    private static void check(boolean actual, String message) {
        if (!actual) throw new AssertionError(message);
    }

    private static byte[] frame(int opcode, int count) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(0x80 | opcode);
        if (count < 126) {
            out.write(0x80 | count);
        } else if (count <= 0xffff) {
            out.write(0xfe); out.write(count >> 8); out.write(count);
        } else {
            out.write(0xff);
            for (int i = 7; i >= 0; i--) out.write((int)((long)count >>> (8*i)));
        }
        out.write(1); out.write(2); out.write(3); out.write(4);
        for (int i = 0; i < count; i++) out.write(i);
        return out.toByteArray();
    }

    private static boolean send(RelayActivity.WebSocketStream stream, byte[] bytes) {
        boolean used = false;
        for (byte b : bytes) used |= stream.forwardedToReceiver(new byte[]{b},1);
        return used;
    }

    private static RelayActivity.WebSocketStream handshake(String response) {
        RelayActivity.WebSocketStream stream = new RelayActivity.WebSocketStream();
        check(!send(stream,ascii("GET /xr HTTP/1.1\r\nHost: localhost\r\n\r\n")), "handshake must not renew");
        for (byte b : ascii(response)) stream.fromReceiver(new byte[]{b},1);
        return stream;
    }

    public static void main(String[] args) {
        RelayActivity clock = new RelayActivity(1000);
        long idle = RelayActivity.IDLE_MS;
        check(clock.remaining(1000 + idle) == 0, "unused receiver expires");
        RelayActivity.WebSocketStream active = handshake("HTTP/1.1 101 Switching Protocols\r\n\r\n");
        check(!send(active,frame(9,2)), "ping must not extend lease");
        check(!send(active,frame(10,9)), "pong must not extend lease");
        check(!send(active,frame(1,0)), "empty data frame must not extend lease");
        for (int size : new int[]{1,125,126,600,66000}) {
            byte[] data = frame(1,size);
            for (int i=0; i < data.length-1; i++) {
                check(!active.forwardedToReceiver(new byte[]{data[i]},1),"incomplete message");
            }
            check(active.forwardedToReceiver(new byte[]{data[data.length-1]},1),"complete data frame");
        }
        check(!send(active,frame(8,0)),"close must not renew");
        for (String response : new String[]{"HTTP/1.1 403 Forbidden\r\n\r\n", "HTTP/1.1 200 OK\r\n\r\n"}) {
            check(!send(handshake(response),frame(1,10)), "ordinary HTTP or rejected upgrade");
        }
        for (int n=1; n<=4; n++) {
            long deadline = 1000 + n*idle;
            clock.used(deadline - 5);
            check(clock.remaining(deadline) == idle - 5, "active session survives multiperiod control");
        }
        long last = 1000+4*idle-5;
        clock.used(last-1000);
        check(clock.remaining(last+idle-1)==1 && clock.remaining(last+idle)==0, "idle lease still expires");
    }
}
