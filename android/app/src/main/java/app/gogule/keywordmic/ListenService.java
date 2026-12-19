package app.gogule.keywordmic;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.SharedPreferences;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.IBinder;
import android.os.PowerManager;
import android.util.Log;

import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;

/**
 * Asculta continuu microfonul si trimite PCM 16 kHz in timp real (TCP) catre
 * mumble-keyword-bot-ul de pe VPS; botul detecteaza fraza pe masura ce vorbesti.
 */
public class ListenService extends Service {
    public static final String ACTION_START = "app.gogule.keywordmic.START";
    public static final String ACTION_STOP = "app.gogule.keywordmic.STOP";

    static volatile String STATUS = "Oprit";
    static volatile int LEVEL = 0;
    static volatile int GAIN = 4;   // amplificare microfon 1..16
    static volatile boolean ACTIVE = false;

    private static final String TAG = "keywordmic";
    private static final String PREFS = "km";
    private static final String CHANNEL = "listen";
    private static final int NOTIF_ID = 1;

    private static final int RATE = 16000;

    private volatile boolean running;
    private Thread worker;
    private AudioRecord rec;
    private Socket sock;
    private PowerManager.WakeLock wakeLock;

    @Override
    public void onCreate() {
        super.onCreate();
        getSystemService(NotificationManager.class)
                .createNotificationChannel(new NotificationChannel(
                        CHANNEL, "Ascultare", NotificationManager.IMPORTANCE_LOW));
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stopListening();
            stopSelf();
            return START_NOT_STICKY;
        }
        startForeground(NOTIF_ID, buildNotif());
        if (!running) {
            running = true;
            ACTIVE = true;
            wakeLock = getSystemService(PowerManager.class)
                    .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "keywordmic:listen");
            wakeLock.acquire();
            worker = new Thread(this::loop, "listen");
            worker.start();
        }
        return START_STICKY;
    }

    private Notification buildNotif() {
        PendingIntent open = PendingIntent.getActivity(this, 0,
                new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        PendingIntent stop = PendingIntent.getService(this, 1,
                new Intent(this, ListenService.class).setAction(ACTION_STOP),
                PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL)
                .setContentTitle("Keyword Bot")
                .setContentText("Ascult continuu")
                .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setOngoing(true)
                .setContentIntent(open)
                .addAction(new Notification.Action.Builder(
                        android.R.drawable.ic_media_pause, "Opreste", stop).build())
                .build();
    }

    private AudioRecord openRec() {
        int[] rates = {RATE, 48000};
        for (int rate : rates) {
            try {
                int min = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO,
                        AudioFormat.ENCODING_PCM_16BIT);
                if (min <= 0) continue;
                AudioRecord r = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION,
                        rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                        Math.max(min * 2, rate / 5));
                if (r.getState() == AudioRecord.STATE_INITIALIZED) return r;
                r.release();
            } catch (Exception e) {
                Log.w(TAG, "open " + rate + ": " + e);
            }
        }
        return null;
    }

    private void loop() {
        rec = openRec();
        if (rec == null) {
            STATUS = "Microfon indisponibil";
            running = false;
            ACTIVE = false;
            stopSelf();
            return;
        }
        int rate = rec.getSampleRate();
        int step = Math.max(1, rate / RATE);      // 48000 -> 3
        int rawFrame = rate / 50 * 2;             // 20 ms la rata nativa
        byte[] raw = new byte[rawFrame];
        byte[] f16 = new byte[rawFrame];
        byte[] scaled = new byte[rawFrame * 16];
        OutputStream out = null;

        STATUS = "Ascult...";
        try {
            rec.startRecording();
        } catch (Exception e) {
            Log.e(TAG, "start: " + e);
            STATUS = "Microfon blocat";
            running = false;
            ACTIVE = false;
            stopSelf();
            return;
        }

        while (running) {
            int n;
            try {
                n = rec.read(raw, 0, raw.length);
            } catch (Exception e) {
                sleep(50);
                continue;
            }
            if (n <= 0) {
                sleep(30);
                continue;
            }
            int m = down(raw, n, f16, step);
            LEVEL = rms(f16, m);
            if (out == null) {
                try {
                    sock = new Socket();
                    SharedPreferences p = getSharedPreferences(PREFS, MODE_PRIVATE);
                    String host = p.getString("host", "").trim();
                    int port = p.getInt("port", 9011);
                    if (host.isEmpty()) {
                        STATUS = "Seteaza host in aplicatie";
                        sleep(1000);
                        continue;
                    }
                    sock.connect(new InetSocketAddress(host, port), 8000);
                    sock.setTcpNoDelay(true);
                    out = sock.getOutputStream();
                    STATUS = "Live";
                } catch (Exception e) {
                    STATUS = "Reconectare: " + e.getClass().getSimpleName();
                    sleep(1000);
                    continue;
                }
            }
            try {
                int g = Math.max(1, Math.min(16, GAIN));
                if (g != 1) {
                    for (int i = 0; i + 1 < m; i += 2) {
                        int v = (short) ((f16[i] & 0xff) | (f16[i + 1] << 8));
                        v = Math.max(-32768, Math.min(32767, v * g));
                        scaled[i] = (byte) v;
                        scaled[i + 1] = (byte) (v >> 8);
                    }
                    out.write(scaled, 0, m);
                } else {
                    out.write(f16, 0, m);
                }
            } catch (Exception e) {
                Log.w(TAG, "stream: " + e);
                try {
                    sock.close();
                } catch (Exception ignored) {
                }
                out = null;
                STATUS = "Reconectare...";
                sleep(500);
            }
        }

        try {
            rec.stop();
        } catch (Exception ignored) {
        }
        rec.release();
        rec = null;
        try {
            if (sock != null) sock.close();
        } catch (Exception ignored) {
        }
        STATUS = "Oprit";
    }

    /** Rata nativa -> 16 kHz s16 mono: media a 'step' esantioane. Intoarce bytes scrisi. */
    private static int down(byte[] in, int n, byte[] out, int step) {
        int samples = n / 2;
        int o = 0;
        for (int i = 0; i + step <= samples && o + 2 <= out.length; i += step) {
            int s = 0;
            for (int k = 0; k < step; k++) {
                int idx = 2 * (i + k);
                s += (short) ((in[idx] & 0xff) | (in[idx + 1] << 8));
            }
            short v = (short) (s / step);
            out[o++] = (byte) v;
            out[o++] = (byte) (v >> 8);
        }
        return o;
    }

    private static int rms(byte[] b, int n) {
        long s = 0;
        int count = n / 2;
        for (int i = 0; i + 1 < n; i += 2) {
            int v = (short) ((b[i] & 0xff) | (b[i + 1] << 8));
            s += (long) v * v;
        }
        return (int) Math.sqrt(s / Math.max(1, count));
    }

    private static void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ignored) {
        }
    }

    private void stopListening() {
        running = false;
        ACTIVE = false;
        if (rec != null) {
            try {
                rec.stop();
            } catch (Exception ignored) {
            }
        }
        try {
            if (sock != null) sock.close();
        } catch (Exception ignored) {
        }
        if (worker != null) {
            try {
                worker.join(3000);
            } catch (InterruptedException ignored) {
            }
            worker = null;
        }
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        stopForeground(STOP_FOREGROUND_REMOVE);
        STATUS = "Oprit";
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
