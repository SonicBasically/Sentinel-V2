package com.sentinel.v2;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.AssetFileDescriptor;
import android.media.AudioAttributes;
import android.media.AudioManager;
import android.media.MediaPlayer;
import androidx.core.app.NotificationCompat;
import org.json.JSONObject;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Phone side of the Emergency alarm. The PC or the phone button sets the alarm; the background
 * service sees it within a few seconds and sounds it here at max volume, even with the app closed.
 * Stop on the notification clears it everywhere.
 */
final class SentinelEmergency {
    static final String ACTION_STOP = "com.sentinel.v2.EMERGENCY_STOP";
    static final String CHANNEL = "sentinel_emergency";
    static final int NOTIFICATION_ID = 4343;
    private static final Object LOCK = new Object();
    private static MediaPlayer player;
    private static boolean sounding = false;

    private SentinelEmergency() {}

    /** Called by the service after each check of /emergency/status. */
    static void update(Context ctx, JSONObject status) {
        if (status.optBoolean("active", false)) {
            start(ctx);
        } else {
            stop(ctx);
        }
    }

    static void start(Context ctx) {
        synchronized (LOCK) {
            if (sounding) return;
            sounding = true;
        }
        maxVolume(ctx);
        ensureChannel(ctx);
        try {
            MediaPlayer mp = new MediaPlayer();
            mp.setAudioAttributes(new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ALARM)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build());
            AssetFileDescriptor afd = ctx.getResources().openRawResourceFd(R.raw.emergency_siren);
            mp.setDataSource(afd.getFileDescriptor(), afd.getStartOffset(), afd.getLength());
            afd.close();
            mp.setLooping(true);
            mp.setVolume(1f, 1f);
            mp.prepare();
            mp.start();
            player = mp;
        } catch (Exception ignored) {
            // Sound failed, but keep the notification so the alarm is still visible.
        }
        showNotification(ctx);
    }

    static void stop(Context ctx) {
        synchronized (LOCK) {
            if (!sounding) return;
            sounding = false;
        }
        MediaPlayer mp = player;
        player = null;
        try {
            if (mp != null) {
                mp.stop();
                mp.release();
            }
        } catch (Exception ignored) {
        }
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null) nm.cancel(NOTIFICATION_ID);
    }

    /** Stop button on the notification: silence here and clear the alarm on the PC. */
    static void stopAndClear(Context ctx) {
        stop(ctx);
        new Thread(() -> clearOnBackend(ctx)).start();
    }

    private static void clearOnBackend(Context ctx) {
        SharedPreferences p = ctx.getSharedPreferences(SentinelService.PREFS, Context.MODE_PRIVATE);
        String base = p.getString(SentinelService.KEY_BACKEND, "");
        String key = p.getString(SentinelService.KEY_APIKEY, "");
        if (base.isEmpty() || key.isEmpty()) return;
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(base + "/emergency/clear").openConnection();
            try {
                c.setRequestMethod("POST");
                c.setDoOutput(true);
                c.setConnectTimeout(4000);
                c.setReadTimeout(6000);
                c.setRequestProperty("X-Api-Key", key);
                c.setRequestProperty("Content-Type", "application/json");
                try (OutputStream out = c.getOutputStream()) {
                    out.write("{\"by\":\"phone\"}".getBytes("UTF-8"));
                }
                c.getResponseCode();
            } finally {
                c.disconnect();
            }
        } catch (Exception ignored) {
        }
    }

    static void maxVolume(Context ctx) {
        AudioManager am = (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE);
        if (am == null) return;
        int[] streams = {AudioManager.STREAM_ALARM, AudioManager.STREAM_MUSIC,
            AudioManager.STREAM_RING, AudioManager.STREAM_NOTIFICATION};
        for (int s : streams) {
            try {
                am.setStreamVolume(s, am.getStreamMaxVolume(s), 0);
            } catch (Exception ignored) {
            }
        }
    }

    private static void ensureChannel(Context ctx) {
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        NotificationChannel ch = new NotificationChannel(CHANNEL, "Emergency alarm",
            NotificationManager.IMPORTANCE_HIGH);
        ch.setDescription("Loud alarm and full-screen alert from the Emergency button");
        ch.setSound(null, null); // the siren is played by this class, not the channel
        ch.enableVibration(true);
        nm.createNotificationChannel(ch);
    }

    private static void showNotification(Context ctx) {
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        Intent launch = ctx.getPackageManager().getLaunchIntentForPackage(ctx.getPackageName());
        if (launch == null || nm == null) return;
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent open = PendingIntent.getActivity(ctx, 4344, launch,
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Intent stopIntent = new Intent(ctx, SentinelService.class).setAction(ACTION_STOP);
        PendingIntent stop = PendingIntent.getService(ctx, 4345, stopIntent,
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification n = new NotificationCompat.Builder(ctx, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_dialog_alert)
            .setContentTitle("HELP NEEDED")
            .setContentText("Emergency alarm is on. Tap I'M OK to stop it.")
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setOngoing(true)
            .setVibrate(new long[]{0, 800, 400})
            .setContentIntent(open)
            .setFullScreenIntent(open, true)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "I'M OK - STOP ALARM", stop)
            .build();
        nm.notify(NOTIFICATION_ID, n);
    }
}
