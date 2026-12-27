package local.questg1.launcher;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.Proxy;
import java.net.URL;
import java.util.function.BooleanSupplier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLSocketFactory;
import org.json.JSONObject;

/** Authenticated startup only; no SSH credentials or general command interface. */
final class ReceiverRecovery {
    interface Progress { void update(String message); }
    static final class Failure extends IOException {
        Failure(String message) { super(message); }
    }

    static void ensure(String host, String pairing, SSLSocketFactory tls,
                       BooleanSupplier cancelled, Progress progress) throws Exception {
        long deadline = System.nanoTime() + 30_000_000_000L;
        String last = "正在检查 G01 接收服务";
        progress.update(last);
        while (!cancelled.getAsBoolean()) {
            HttpsURLConnection connection = (HttpsURLConnection)
                new URL("https://" + host + ":18767/v1/ensure-running").openConnection(Proxy.NO_PROXY);
            try {
                connection.setSSLSocketFactory(tls);
                connection.setConnectTimeout(3000);
                connection.setReadTimeout(5000);
                connection.setRequestMethod("POST");
                connection.setRequestProperty("Authorization", "Bearer " + pairing);
                connection.setRequestProperty("Accept", "application/json");
                connection.setDoOutput(true);
                connection.setFixedLengthStreamingMode(0);
                connection.getOutputStream().close();
                int code = connection.getResponseCode();
                if (code == 403) throw new Failure("配对认证失败，请使用已配对的应用。");
                if (code != 200 && code != 503) throw new Failure("连接管理接口不可用，请检查机器人组件版本。");
                InputStream stream = code == 200 ? connection.getInputStream() : connection.getErrorStream();
                if (stream == null) throw new Failure("连接管理接口未返回状态。");
                ByteArrayOutputStream data = new ByteArrayOutputStream();
                try (InputStream input = stream) {
                    byte[] buffer = new byte[1024];
                    for (int read; (read = input.read(buffer)) != -1;) {
                        if (data.size() + read > 16384) throw new Failure("连接状态响应过大。");
                        data.write(buffer, 0, read);
                    }
                }
                JSONObject result = new JSONObject(data.toString("UTF-8"));
                String state = result.getString("state");
                last = result.getString("message");
                progress.update(last);
                if (code == 200 && state.equals("ready") && result.optBoolean("ready", false)) return;
                if (state.equals("maintenance") || state.equals("disabled") || state.equals("busy") || state.equals("unauthorized"))
                    throw new Failure(last);
            } finally { connection.disconnect(); }
            if (System.nanoTime() >= deadline) throw new Failure(last + "；暂未就绪，请稍后重试。");
            Thread.sleep(750);
        }
        throw new Failure("连接已取消。");
    }
}
