package local.questg1.launcher;

import java.io.FileInputStream;

/** Bounded shell diagnostic using the exact app tunnel, without controller input. */
public final class TunnelProbe {
    public static void main(String[] args) throws Exception {
        if (args.length != 2) throw new IllegalArgumentException("TunnelProbe <receiver.crt> <seconds>");
        int seconds = Integer.parseInt(args[1]);
        if (seconds < 1 || seconds > 300) throw new IllegalArgumentException("duration");
        try (FileInputStream cert = new FileInputStream(args[0]);
             G1Tunnel tunnel = new G1Tunnel(cert)) {
            Thread timer = new Thread(() -> {
                try { Thread.sleep(seconds * 1000L); tunnel.close(); }
                catch (Exception ignored) { }
            });
            timer.setDaemon(true); timer.start();
            System.out.println("TUNNEL_PORT=" + tunnel.port());
            try (java.net.Socket probe = tunnel.connect()) {
                System.out.println("TLS_TCP_NODELAY=" + probe.getTcpNoDelay());
            }
            System.out.flush();
            try { tunnel.serve(); }
            catch (java.net.SocketException closed) { }
        }
    }
}
