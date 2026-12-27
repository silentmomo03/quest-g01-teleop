package local.questg1.launcher;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.ResultReceiver;
import android.os.SystemClock;
import java.io.IOException;
import java.io.InputStream;
import java.util.Scanner;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class WirelessService extends Service {
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Handler main = new Handler(Looper.getMainLooper());
    private volatile G1Tunnel tunnel;
    private volatile boolean stopped;
    private ConnectionLease connectionLease;
    private RelayActivity activity;
    private final Runnable expire = new Runnable() {
        @Override public void run() {
            if (stopped || activity == null || connectionLease == null) return;
            long remaining = activity.remaining(SystemClock.elapsedRealtime());
            if (remaining == 0) { stopSelf(); return; }
            connectionLease.renewCpu(remaining);
            main.postDelayed(this, remaining);
        }
    };

    @Override public void onCreate() {
        super.onCreate();
        String channel = "g1_wireless_input";
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(channel,"G01 遥操连接",NotificationManager.IMPORTANCE_LOW));
        startForeground(11, new Notification.Builder(this, channel)
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle("Quest G01 遥操").setContentText("正在连接机器人").build());
    }

    @Override public int onStartCommand(Intent intent, int flags, int id) {
        if (intent == null) { stopSelf(); return START_NOT_STICKY; }
        main.removeCallbacks(expire);
        final RelayActivity sessionActivity = new RelayActivity(SystemClock.elapsedRealtime());
        activity = sessionActivity;
        main.postDelayed(expire, RelayActivity.IDLE_MS);
        ResultReceiver reply = intent.getParcelableExtra("reply");
        // Reacquire on reconnect so the CPU timeout tracks the renewed service lifetime.
        if (connectionLease != null) connectionLease.close();
        try { connectionLease = new ConnectionLease(this); }
        catch (RuntimeException failure) {
            connectionLease = null;
            Bundle data = new Bundle();
            data.putString("error", "无法保持无线连接，请重新打开应用。");
            if (reply != null) reply.send(0, data);
            stopSelf(id); return START_NOT_STICKY;
        }
        worker.execute(() -> {
            try {
                G1Tunnel previous = tunnel;
                tunnel = null;
                if (previous != null) previous.close();
                if (stopped) return;
                String pairing;
                try (InputStream input = getAssets().open("pair.txt"); Scanner scanner = new Scanner(input, "UTF-8")) {
                    pairing = scanner.next().trim();
                }
                if (!pairing.matches("[A-Za-z0-9_-]{24,80}")) throw new ReceiverRecovery.Failure("配对信息格式无效。");
                try (InputStream cert = getAssets().open("receiver.crt")) {
                    ReceiverRecovery.ensure(G1Tunnel.HOST, pairing, ReceiverTls.create(cert), () -> stopped, message -> {
                        Bundle progress = new Bundle();progress.putString("progress", message);
                        if (reply != null) reply.send(2, progress);
                    });
                }
                try (InputStream cert = getAssets().open("receiver.crt")) {
                    G1Tunnel connected = new G1Tunnel(cert,
                        () -> sessionActivity.used(SystemClock.elapsedRealtime()));
                    tunnel = connected;
                    if (stopped) { connected.close(); return; }
                    new Thread(() -> {
                        try { connected.serve(); }
                        catch (IOException closed) {
                            main.post(() -> {
                                if (!stopped && tunnel == connected) stopSelf(id);
                            });
                        }
                    }, "g1-wireless-listener").start();
                }
                Bundle data = new Bundle();
                data.putInt("port", tunnel.port());
                android.util.Log.i("QuestG1", "relay_port=" + tunnel.port());
                if (reply != null) reply.send(1,data);
            } catch (Exception e) {
                Bundle failure = new Bundle();
                String message = "未连上 G01，请确认头显 Wi-Fi 能访问机器人，且接收程序正在运行。";
                if (e instanceof ReceiverRecovery.Failure) message = e.getMessage();
                if (e instanceof javax.net.ssl.SSLException) {
                    message = "G01 的加密连接校验失败，请检查头显日期时间和配对证书。";
                }
                if (e instanceof java.net.SocketTimeoutException) {
                    message = "连接 G01 超时，请检查无线网络和机器人连接管理入口。";
                } else if (e instanceof java.net.UnknownHostException) {
                    message = "无法解析机器人地址，请检查配对地址。";
                } else if (e instanceof java.net.NoRouteToHostException) {
                    message = "当前网络无法到达 G01，请检查头显和机器人的网络连接。";
                } else if (e instanceof java.net.ConnectException) {
                    message = "G01 连接请求失败，请检查连接管理入口和网络互访。";
                }
                failure.putString("error",message);
                if (reply != null) reply.send(0,failure);
                stopSelf(id);
            }
        });
        return START_NOT_STICKY;
    }

    @Override public void onDestroy() {
        stopped = true;
        main.removeCallbacks(expire);
        worker.shutdown();
        if (connectionLease != null) connectionLease.close();
        if (tunnel != null) try { tunnel.close(); } catch (IOException ignored) {}
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
