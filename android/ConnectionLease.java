package local.questg1.launcher;

import android.content.Context;
import android.net.wifi.WifiManager;
import android.os.PowerManager;
import android.os.Build;

/** Keep an active relay awake; all leases end with its bounded foreground service. */
final class ConnectionLease implements AutoCloseable {
    private final PowerManager.WakeLock cpu;
    private final WifiManager.WifiLock highPerformance;
    private final WifiManager.WifiLock lowLatency;

    ConnectionLease(Context context) {
        PowerManager power = context.getSystemService(PowerManager.class);
        WifiManager wifi = context.getApplicationContext().getSystemService(WifiManager.class);
        cpu = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "QuestG1:relay");
        // Android 14 converts HIGH_PERF to LOW_LATENCY; avoid two identical locks.
        highPerformance = Build.VERSION.SDK_INT < 34
            ? wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "QuestG1:relay-background") : null;
        lowLatency = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "QuestG1:relay-foreground");
        cpu.setReferenceCounted(false);
        if (highPerformance != null) highPerformance.setReferenceCounted(false);
        lowLatency.setReferenceCounted(false);
        try {
            renewCpu(RelayActivity.IDLE_MS);
            if (highPerformance != null) highPerformance.acquire();
            lowLatency.acquire();
        } catch (RuntimeException failure) {
            close(); throw failure;
        }
    }

    void renewCpu(long remainingMs) {
        // The small grace lets the main thread perform the idle check before the wake lock times out.
        cpu.acquire(Math.min(RelayActivity.IDLE_MS, remainingMs) + 60_000L);
    }

    @Override public void close() {
        if (lowLatency.isHeld()) lowLatency.release();
        if (highPerformance != null && highPerformance.isHeld()) highPerformance.release();
        if (cpu.isHeld()) cpu.release();
    }
}
