package local.questg1.launcher;

import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.security.GeneralSecurityException;
import java.util.HashSet;
import java.util.Set;
import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/** Connects the headset browser to the one paired G1 input receiver. */
final class G1Tunnel implements AutoCloseable {
    static final String HOST = ReceiverConfig.HOST;
    static final int PORT = 18766;
    private final SSLSocketFactory tls;
    private final ServerSocket listener;
    private final Set<Socket> clients = new HashSet<>();
    private final Runnable controlActivity;

    G1Tunnel(InputStream certificate) throws IOException, GeneralSecurityException {
        this(certificate, () -> {});
    }

    G1Tunnel(InputStream certificate, Runnable controlActivity) throws IOException, GeneralSecurityException {
        this.controlActivity = controlActivity;
        tls = ReceiverTls.create(certificate);
        try (Socket probe = connect()) { /* Verify the receiver before opening the XR page. */ }
        listener = new ServerSocket(0, 8, InetAddress.getByName("127.0.0.1"));
    }

    int port() { return listener.getLocalPort(); }

    SSLSocket connect() throws IOException {
        Socket plain = new Socket();
        try {
            plain.connect(new InetSocketAddress(HOST, PORT), 4000);
            plain.setSoTimeout(5000);
            plain.setTcpNoDelay(true);
            SSLSocket secure = (SSLSocket) tls.createSocket(plain, HOST, PORT, true);
            SSLParameters parameters = secure.getSSLParameters();
            parameters.setEndpointIdentificationAlgorithm("HTTPS");
            secure.setSSLParameters(parameters);
            secure.startHandshake();
            secure.setSoTimeout(60000);
            return secure;
        } catch (IOException | RuntimeException ex) {
            plain.close();
            throw ex;
        }
    }

    void serve() throws IOException {
        while (!listener.isClosed()) {
            Socket client = listener.accept();
            synchronized (clients) {
                if (listener.isClosed() || clients.size() >= 8) { client.close(); continue; }
                clients.add(client);
            }
            new Thread(() -> forward(client), "quest-g1-connection").start();
        }
    }

    private void forward(Socket client) {
        try (Socket local = client) {
            Socket connected;
            try {
                connected = connect();
            } catch (IOException failure) {
                // Consume the GET headers so closing the socket preserves the error page.
                local.setSoTimeout(2000);
                int tail = 0;
                for (int count = 0; count < 8192 && tail != 0x0d0a0d0a; count++) {
                    int value = local.getInputStream().read();
                    if (value < 0) return;
                    tail = (tail << 8) | value;
                }
                byte[] body = ("<!doctype html><meta charset=\"utf-8\"><h1>暂时无法连接 G01</h1>"
                        + "<p>请回到应用库打开 G01 遥操作，再点连接。接收程序可能已停止，或无线连接已中断。</p>")
                        .getBytes(java.nio.charset.StandardCharsets.UTF_8);
                String header = "HTTP/1.1 503 Service Unavailable\r\nContent-Type: text/html; charset=utf-8"
                        + "\r\nCache-Control: no-store\r\nConnection: close\r\nContent-Length: "
                        + body.length + "\r\n\r\n";
                local.getOutputStream().write(header.getBytes(java.nio.charset.StandardCharsets.US_ASCII));
                local.getOutputStream().write(body);
                local.getOutputStream().flush();
                return;
            }
            try (Socket remote = connected) {
                local.setTcpNoDelay(true);
                local.setSoTimeout(60000);
                RelayActivity.WebSocketStream activity = new RelayActivity.WebSocketStream();
                Thread upstream = new Thread(() -> pump(local, remote, activity, true), "quest-g1-upload");
                upstream.start();
                pump(remote, local, activity, false);
            }
        } catch (IOException ignored) {
            closeSocket(client);
        } finally {
            synchronized (clients) { clients.remove(client); }
        }
    }

    private void pump(Socket source, Socket destination, RelayActivity.WebSocketStream activity, boolean upstream) {
        try {
            InputStream input = source.getInputStream();
            java.io.OutputStream output = destination.getOutputStream();
            byte[] buffer = new byte[8192];
            for (int read; (read = input.read(buffer)) != -1;) {
                if (!upstream) activity.fromReceiver(buffer, read);
                output.write(buffer, 0, read);
                output.flush();
                if (upstream && activity.forwardedToReceiver(buffer, read)) controlActivity.run();
            }
        } catch (IOException disconnected) {
            // The browser, wireless link or receiver closed this session.
        } finally {
            closeSocket(source);
            closeSocket(destination);
        }
    }

    private static void closeSocket(Socket socket) {
        try { socket.close(); } catch (IOException ignored) {}
    }

    @Override public void close() throws IOException {
        listener.close();
        synchronized (clients) { for (Socket client : clients) closeSocket(client); }
    }
}
