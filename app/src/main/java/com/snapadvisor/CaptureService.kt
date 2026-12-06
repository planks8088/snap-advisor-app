package com.snapadvisor

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ContentValues
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import android.graphics.PixelFormat
import android.graphics.Rect
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.provider.MediaStore
import android.util.DisplayMetrics
import android.util.Log
import android.view.WindowManager
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.google.android.gms.tasks.Tasks
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.TimeUnit

/**
 * Records the screen (with the user's permission), and about once a second hands
 * the latest frame to the Python advisor. Advice appears in the floating bubble.
 */
class CaptureService : Service() {

    companion object {
        const val EXTRA_CODE = "code"
        const val EXTRA_DATA = "data"
        private const val CHANNEL = "snap_advisor"
        private const val TAG = "SnapAdvisor"

        @Volatile
        var running = false
    }

    private var projection: MediaProjection? = null
    private var display: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var overlay: Overlay? = null
    private var thread: HandlerThread? = null
    private var worker: Thread? = null
    private val recognizer by lazy { TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS) }
    private val ocrCache = HashMap<Int, String>()
    private val mainHandler = Handler(Looper.getMainLooper())

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // Must go first: Android stops apps that start a foreground service without showing it.
        startForegroundNow()
        if (intent == null || running) return START_NOT_STICKY

        val code = intent.getIntExtra(EXTRA_CODE, 0)
        val data: Intent? = if (Build.VERSION.SDK_INT >= 33) {
            intent.getParcelableExtra(EXTRA_DATA, Intent::class.java)
        } else {
            @Suppress("DEPRECATION") intent.getParcelableExtra(EXTRA_DATA)
        }
        if (data == null) {
            stopSelf()
            return START_NOT_STICKY
        }

        val mpm = getSystemService(MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val mp = mpm.getMediaProjection(code, data)
        projection = mp

        val ht = HandlerThread("capture").also { it.start() }
        thread = ht
        val handler = Handler(ht.looper)
        mp.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                stopSelf()
            }
        }, handler)

        val (w, h, dpi) = screenSize()
        val ir = ImageReader.newInstance(w, h, PixelFormat.RGBA_8888, 2)
        reader = ir
        display = mp.createVirtualDisplay(
            "snap-advisor", w, h, dpi,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, ir.surface, null, handler
        )

        overlay = Overlay(this).also {
            it.show()
            it.setStatus("Snap Advisor\ngetting ready…")
        }
        running = true
        worker = Thread({ loop(w, h) }, "advisor").also { it.start() }
        return START_NOT_STICKY
    }

    private fun startForegroundNow() {
        val nm = getSystemService(NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL, "Snap Advisor", NotificationManager.IMPORTANCE_LOW)
        )
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
        )
        val n = Notification.Builder(this, CHANNEL)
            .setContentTitle("Snap Advisor is watching")
            .setContentText("Tap to stop or change your deck.")
            .setSmallIcon(android.R.drawable.ic_menu_view)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        } else {
            startForeground(1, n)
        }
    }

    private fun screenSize(): Triple<Int, Int, Int> {
        val wm = getSystemService(WINDOW_SERVICE) as WindowManager
        val dpi = resources.displayMetrics.densityDpi
        val bounds: Rect = if (Build.VERSION.SDK_INT >= 30) {
            wm.maximumWindowMetrics.bounds
        } else {
            val m = DisplayMetrics()
            @Suppress("DEPRECATION") wm.defaultDisplay.getRealMetrics(m)
            Rect(0, 0, m.widthPixels, m.heightPixels)
        }
        return Triple(bounds.width(), bounds.height(), dpi)
    }

    /** Runs on its own thread: start Python, then read a frame about once a second. */
    private fun loop(w: Int, h: Int) {
        val bridge: PyObject
        try {
            if (!Python.isStarted()) Python.start(AndroidPlatform(this))
            bridge = Python.getInstance().getModule("bridge")
            overlay?.setStatus("Snap Advisor\nloading cards…")
            val msg = bridge.callAttr("start", filesDir.absolutePath, MainActivity.deckJson(this)).toString()
            Log.i(TAG, msg)
            overlay?.setStatus("Snap Advisor $version\nwatching…")
        } catch (e: Throwable) {
            Log.e(TAG, "start failed", e)
            overlay?.setAdvice("Couldn't start\n(tap)", e.toString())
            return
        }

        val frameFile = File(cacheDir, "frame.jpg")
        // Shows "Thinking…" in the bubble while a new turn's advice is worked out.
        val thinking = object : ProgressListener {
            override fun report(text: String) {
                overlay?.setStatus(text)
            }
        }
        var previous: IntArray? = null   // thumbnail of the last frame
        var analysed: IntArray? = null   // thumbnail of the last frame that was read
        var analysedButton: IntArray? = null   // ...and of its End Turn button
        var analysedAt = 0L
        var lookAgain = false   // that frame wasn't your turn yet (or couldn't be read)
        var stalled = 0          // frames in a row read without advice for a reason worth checking
        var diagnosedTurn = -1   // the turn a "no advice" screenshot was last saved for
        val watchdog = Runnable { overlay?.setStatus("Still working…\n(this is taking long)") }
        var prevButton: IntArray? = null   // End Turn button in the last frame
        var lastStill = SystemClock.elapsedRealtime()   // when the whole screen last held still
        while (running) {
            try {
                Thread.sleep(400)
                // The open details panel covers the board, so frames now would be misread.
                // But the End Turn button isn't covered: when it changes (a new turn), close
                // the details and carry on reading.
                if (overlay?.expanded == true) {
                    val f = grab(w, h) ?: continue
                    val b = buttonThumb(f)
                    f.recycle()
                    if (analysedButton != null && !sameButton(b, analysedButton)) overlay?.closeDetails()
                    previous = null
                    continue
                }
                val frame = grab(w, h) ?: continue
                // Only read a frame once the screen has stopped changing (same as the
                // previous frame), and only once per settled screen.
                val thumb = thumbnail(frame)
                val button = buttonThumb(frame)
                val rows = handRows(frame)
                val now = SystemClock.elapsedRealtime()
                val still = previous != null && similar(thumb, previous)
                if (still) lastStill = now
                // Some locations animate across the board all turn (Mindscape before it swaps
                // hands, swirls): the whole screen never holds still. After 2 seconds of that,
                // a frame whose hand and End Turn button are still, and most of the rest too,
                // counts as settled.
                val busy = !still && previous != null && prevButton != null && now - lastStill >= 2000 &&
                    sameButton(button, prevButton) && quiet(thumb, previous, rows)
                previous = thumb
                prevButton = button
                if (!still && !busy) {
                    frame.recycle()
                    continue
                }
                // The End Turn button lighting up when your turn has finished starting is a
                // small change to the whole screen, but it's what says you can play: compare
                // the button on its own. And if the last frame read wasn't your turn yet, look
                // again every so often even when nothing seems to have changed.
                val seen = analysed != null && (similar(thumb, analysed) || (busy && quiet(thumb, analysed, rows))) &&
                    analysedButton != null && sameButton(button, analysedButton)
                if (seen && !(lookAgain && now - analysedAt >= 1500)) {
                    frame.recycle()
                    continue
                }
                analysed = thumb
                analysedButton = button
                analysedAt = now
                FileOutputStream(frameFile).use { frame.compress(Bitmap.CompressFormat.JPEG, 92, it) }
                val names = readLocationNames(frame)
                // The advisor can ask for the text in any part of this frame (one card's name).
                val reader = FrameText(frame)
                // If a reading ever took far too long, say so rather than sit on old advice.
                mainHandler.postDelayed(watchdog, 25_000)
                val out = try {
                    JSONObject(bridge.callAttr("analyze", frameFile.absolutePath, names, true, thinking, reader).toString())
                } finally {
                    mainHandler.removeCallbacks(watchdog)
                    frame.recycle()
                }
                val state = out.optString("state")
                val why = out.optString("why")
                // Look again soon when it isn't your turn yet, or a frame couldn't be read well
                // (a hand that couldn't be made out: no advice from a half-read hand; a turn
                // number that couldn't be read).
                lookAgain = state == "error" || (state == "waiting" &&
                    (out.optString("phase") in setOf("not_my_turn", "retry") || why == "couldn't read the turn number"))
                // A screen that keeps giving no advice for a reason other than "already advised"
                // or "not your turn": save it (with what was read) so it can be checked.
                stalled = if (state == "waiting" && why.isNotEmpty() && why != "advised" && why != "not your turn yet") stalled + 1 else 0
                val turnNow = out.optInt("turn", 0)
                if (stalled >= 3 && turnNow != diagnosedTurn && getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE)
                        .getBoolean(MainActivity.KEY_SAVE_SHOTS, false)) {
                    diagnosedTurn = turnNow
                    saveForTraining(frameFile, turnNow, out.optString("debug"), "snap_noadvice")
                }
                val learned = out.optJSONArray("deck")
                if (state != "game_over" && learned != null && learned.length() > 0) {
                    // A new match began without the last one's end screen: keep what it taught
                    saveDeck(learned)
                }
                when (state) {
                    "waiting" -> {
                        if (out.has("short")) overlay?.setAdvice(out.optString("short"), out.optString("long"))
                        else if (out.has("status")) overlay?.setStatus(out.optString("status"))
                    }
                    "advice" -> {
                        overlay?.setAdvice(out.optString("short"), out.optString("long"))
                        if (getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE)
                                .getBoolean(MainActivity.KEY_SAVE_SHOTS, false)) {
                            saveForTraining(frameFile, out.optInt("turn", 0), out.optString("debug"))
                        }
                    }
                    "game_over" -> {
                        val deck = out.optJSONArray("deck")
                        if (deck != null && deck.length() > 0) {
                            // Learned from the match: cards you played that weren't in your list
                            saveDeck(deck)
                            overlay?.setAdvice("Match over\n" + out.optString("deck_note"),
                                out.optString("deck_note") + "\n\nThe app updated your deck list from the " +
                                    "cards you played. Change it on the app's main screen if it's wrong.")
                        } else {
                            overlay?.setStatus("Match over\nwatching…")
                        }
                    }
                    "error" -> {
                        Log.e(TAG, out.optString("error"))
                        overlay?.setAdvice("Error\n(tap)", out.optString("error"))
                    }
                }
            } catch (e: InterruptedException) {
                break
            } catch (e: Throwable) {
                Log.e(TAG, "frame failed", e)
            }
        }
    }

    /**
     * Copy a frame into Pictures/SnapAdvisor, where you can find and share it. What the
     * advisor read and advised is printed in a panel under the game's picture, so a
     * screenshot sent for checking shows how it was understood.
     */
    /** The app's version ("v27": the GitHub build number), shown so screenshots say which build. */
    private val version: String by lazy {
        try {
            packageManager.getPackageInfo(packageName, 0).versionName ?: ""
        } catch (e: Exception) {
            ""
        }
    }

    private fun saveDeck(deck: org.json.JSONArray) {
        val names = (0 until deck.length()).joinToString("\n") { deck.getString(it) }
        getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE).edit()
            .putString(MainActivity.KEY_DECK, names)
            .putBoolean(DeckBuilderActivity.KEY_DECK_CHANGED, true).apply()
    }

    private fun saveForTraining(frame: File, turn: Int, debug: String = "", prefix: String = "snap") {
        val file = if (debug.isBlank()) frame else try {
            withReadingPanel(frame, "App $version\n" + debug)
        } catch (e: Throwable) {
            Log.e(TAG, "couldn't add the reading panel", e)
            frame
        }
        try {
            val values = ContentValues().apply {
                put(MediaStore.Images.Media.DISPLAY_NAME, "${prefix}_turn${turn}_${System.currentTimeMillis()}.jpg")
                put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg")
                if (Build.VERSION.SDK_INT >= 29) {
                    put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/SnapAdvisor")
                }
            }
            val uri = contentResolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values) ?: return
            contentResolver.openOutputStream(uri)?.use { out -> file.inputStream().use { it.copyTo(out) } }
        } catch (e: Throwable) {
            Log.e(TAG, "couldn't save screenshot", e)
        }
    }

    /** The frame with the reading written in a white panel below it. */
    private fun withReadingPanel(frame: File, text: String): File {
        val img = BitmapFactory.decodeFile(frame.absolutePath) ?: return frame
        val s = img.width / 1080f
        val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.BLACK
            textSize = 26f * s
            typeface = Typeface.MONOSPACE
        }
        // wrap long lines to the picture's width
        val maxChars = ((img.width - 24 * s) / paint.measureText("M")).toInt().coerceAtLeast(20)
        val lines = text.split("\n").flatMap { line ->
            if (line.length <= maxChars) listOf(line) else line.chunked(maxChars)
        }
        val lineH = 32f * s
        val panel = (lines.size * lineH + 24 * s).toInt()
        val out = Bitmap.createBitmap(img.width, img.height + panel, Bitmap.Config.ARGB_8888)
        val c = Canvas(out)
        c.drawColor(Color.WHITE)
        c.drawBitmap(img, 0f, 0f, null)
        var y = img.height + 12 * s + 26f * s
        for (line in lines) {
            c.drawText(line, 12 * s, y, paint)
            y += lineH
        }
        img.recycle()
        val f = File(cacheDir, "frame_read.jpg")
        FileOutputStream(f).use { out.compress(Bitmap.CompressFormat.JPEG, 92, it) }
        out.recycle()
        return f
    }

    /** The latest screen frame, cropped to the screen size (rows can be padded). */
    private fun grab(w: Int, h: Int): Bitmap? {
        val image = reader?.acquireLatestImage() ?: return null
        try {
            val plane = image.planes[0]
            val pixelStride = plane.pixelStride
            val rowPadding = plane.rowStride - pixelStride * w
            val padded = Bitmap.createBitmap(w + rowPadding / pixelStride, h, Bitmap.Config.ARGB_8888)
            padded.copyPixelsFromBuffer(plane.buffer)
            if (rowPadding == 0) return padded
            val cropped = Bitmap.createBitmap(padded, 0, 0, w, h)
            padded.recycle()
            return cropped
        } finally {
            image.close()
        }
    }

    /**
     * Read the three location names with Google's on-device text reader. Positions
     * are the advisor's (measured on a 1080-wide screen) scaled to this screen.
     * A name is only re-read when its part of the screen changes.
     */
    private fun readLocationNames(frame: Bitmap): String {
        val start = SystemClock.elapsedRealtime()
        val bands = arrayOf(intArrayOf(40, 340, 1020), intArrayOf(392, 692, 995), intArrayOf(745, 1045, 1020))
        val s = frame.width / 1080f
        val dy = (frame.height / s - 2316f) / 2f
        val names = JSONArray()
        for ((i, b) in bands.withIndex()) {
            val x0 = (b[0] * s).toInt()
            val x1 = (b[1] * s).toInt()
            val y0 = ((b[2] - 28 + dy) * s).toInt().coerceAtLeast(0)
            val y1 = ((b[2] + 28 + dy) * s).toInt().coerceAtMost(frame.height)
            if (x1 <= x0 || y1 <= y0) {
                names.put("")
                continue
            }
            val band = Bitmap.createBitmap(frame, x0, y0, x1 - x0, y1 - y0)
            val key = 31 * i + fingerprint(band)
            val text = ocrCache.getOrPut(key) {
                try {
                    Tasks.await(recognizer.process(InputImage.fromBitmap(band, 0)), 4, TimeUnit.SECONDS).text.replace("\n", " ")
                } catch (e: Throwable) {
                    ""
                }
            }
            if (ocrCache.size > 200) ocrCache.clear()
            band.recycle()
            names.put(text)
        }
        names.put(readButton(frame, s, dy))
        names.put(readHandNames(frame, s, dy))
        names.put(readLines(frame, s, dy, 430f, 1730f))   // names on board cards, both sides
        names.put(SystemClock.elapsedRealtime() - start)   // how long this took, in ms
        return names.toString()
    }

    /**
     * Names printed on the cards in your hand, with where they are (in the 1080-wide
     * layout the Python side uses), so a card can be recognised even when it isn't
     * in your deck list or its art hasn't been seen before.
     */
    private fun readHandNames(frame: Bitmap, s: Float, dy: Float): JSONArray =
        readLines(frame, s, dy, 1890f, 2085f)

    /** Text lines in a horizontal band of the screen, with their centres in 1080-wide layout units. */
    private fun readLines(frame: Bitmap, s: Float, dy: Float, top: Float, bottom: Float): JSONArray {
        val out = JSONArray()
        val y0 = ((top + dy) * s).toInt().coerceAtLeast(0)
        val y1 = ((bottom + dy) * s).toInt().coerceAtMost(frame.height)
        if (y1 <= y0) return out
        val band = Bitmap.createBitmap(frame, 0, y0, frame.width, y1 - y0)
        try {
            val result = Tasks.await(recognizer.process(InputImage.fromBitmap(band, 0)), 4, TimeUnit.SECONDS)
            for (block in result.textBlocks) {
                for (line in block.lines) {
                    val box = line.boundingBox ?: continue
                    out.put(JSONObject()
                        .put("t", line.text)
                        .put("x", (box.exactCenterX() / s).toDouble())
                        .put("y", (y0 / s - dy + box.exactCenterY() / s).toDouble()))
                }
            }
        } catch (e: Throwable) {
            // no names this time; the art and the cost and power still work
        }
        band.recycle()
        return out
    }

    /**
     * Reads the text in one part of a frame for the Python side, which gives the part in
     * its 1080-wide layout units (for example, the name printed on one card in hand).
     */
    inner class FrameText(private val frame: Bitmap) : TextReader {
        private val s = frame.width / 1080f
        private val dy = (frame.height / s - 2316f) / 2f

        override fun read(x0: Double, y0: Double, x1: Double, y1: Double): String {
            if (frame.isRecycled) return ""
            val l = (x0 * s).toInt().coerceIn(0, frame.width - 1)
            val r = (x1 * s).toInt().coerceIn(l + 1, frame.width)
            val t = ((y0 + dy) * s).toInt().coerceIn(0, frame.height - 1)
            val b = ((y1 + dy) * s).toInt().coerceIn(t + 1, frame.height)
            val part = Bitmap.createBitmap(frame, l, t, r - l, b - t)
            // Small text reads better a little bigger.
            val big = if (part.height < 120) Bitmap.createScaledBitmap(part, part.width * 2, part.height * 2, true) else part
            val text = try {
                Tasks.await(recognizer.process(InputImage.fromBitmap(big, 0)), 4, TimeUnit.SECONDS).text.replace("\n", " ")
            } catch (e: Throwable) {
                ""
            }
            if (big !== part) big.recycle()
            part.recycle()
            return text
        }
    }

    /** Text on the End Turn button: "End Turn 5/6", "End Turn Final Turn", ... */
    private fun readButton(frame: Bitmap, s: Float, dy: Float): String {
        val x0 = (720 * s).toInt().coerceAtLeast(0)
        val x1 = (1075 * s).toInt().coerceAtMost(frame.width)
        val y0 = ((2090 + dy) * s).toInt().coerceAtLeast(0)
        val y1 = ((2280 + dy) * s).toInt().coerceAtMost(frame.height)
        if (x1 <= x0 || y1 <= y0) return ""
        val band = Bitmap.createBitmap(frame, x0, y0, x1 - x0, y1 - y0)
        // Not cached: "5/6" and "6/6" look alike to the coarse fingerprint.
        val text = try {
            Tasks.await(recognizer.process(InputImage.fromBitmap(band, 0)), 4, TimeUnit.SECONDS).text.replace("\n", " ")
        } catch (e: Throwable) {
            ""
        }
        band.recycle()
        return text
    }

    /** A tiny greyscale copy of the frame, for spotting whether anything changed. */
    private fun thumbnail(frame: Bitmap): IntArray {
        val small = Bitmap.createScaledBitmap(frame, 36, 78, true)
        val px = IntArray(36 * 78)
        small.getPixels(px, 0, 36, 0, 0, 36, 78)
        small.recycle()
        for (i in px.indices) {
            val p = px[i]
            px[i] = ((p shr 16 and 0xFF) * 3 + (p shr 8 and 0xFF) * 6 + (p and 0xFF)) / 10
        }
        return px
    }

    /** A small greyscale copy of the End Turn button. */
    private fun buttonThumb(frame: Bitmap): IntArray {
        val s = frame.width / 1080f
        val dy = (frame.height / s - 2316f) / 2f
        val x0 = (720 * s).toInt().coerceIn(0, frame.width - 1)
        val x1 = (1075 * s).toInt().coerceIn(x0 + 1, frame.width)
        val y0 = ((2090 + dy) * s).toInt().coerceIn(0, frame.height - 1)
        val y1 = ((2280 + dy) * s).toInt().coerceIn(y0 + 1, frame.height)
        val band = Bitmap.createBitmap(frame, x0, y0, x1 - x0, y1 - y0)
        val small = Bitmap.createScaledBitmap(band, 24, 12, true)
        band.recycle()
        val px = IntArray(24 * 12)
        small.getPixels(px, 0, 24, 0, 0, 24, 12)
        small.recycle()
        for (i in px.indices) {
            val p = px[i]
            px[i] = ((p shr 16 and 0xFF) * 3 + (p shr 8 and 0xFF) * 6 + (p and 0xFF)) / 10
        }
        return px
    }

    /** Same button: its glow animates a little, but lit vs dimmed or "5/6" vs "Final Turn" differ a lot. */
    private fun sameButton(a: IntArray, b: IntArray): Boolean {
        var total = 0L
        for (i in a.indices) total += kotlin.math.abs(a[i] - b[i])
        return total.toDouble() / a.size < 12.0
    }

    /** Thumbnail rows (of 78) that show your hand. */
    private fun handRows(frame: Bitmap): IntRange {
        val s = frame.width / 1080f
        val dy = (frame.height / s - 2316f) / 2f
        val r0 = (((1500 + dy) * s) / frame.height * 78).toInt().coerceIn(0, 77)
        val r1 = (((1990 + dy) * s) / frame.height * 78).toInt().coerceIn(r0, 77)
        return r0..r1
    }

    /** Same screen apart from a lively part: a location's animation (Mindscape's streaks
     *  before it swaps hands, swirls, the doubled cube) can keep a good part of the screen
     *  moving all turn, however strongly. Your hand must be still (no card being picked
     *  up or dragged) and at least 60% of the screen unchanged. */
    private fun quiet(a: IntArray, b: IntArray, handRows: IntRange): Boolean {
        var hand = 0
        var handCount = 0
        var all = 0
        for (i in a.indices) {
            val moved = kotlin.math.abs(a[i] - b[i]) > 20
            if (moved) all++
            if (i / 36 in handRows) {
                handCount++
                if (moved) hand++
            }
        }
        return (handCount == 0 || hand <= handCount * 0.12) && all <= a.size * 0.4
    }

    /** Same screen, allowing for the game's small background animations. */
    private fun similar(a: IntArray, b: IntArray): Boolean {
        var total = 0L
        for (i in a.indices) total += kotlin.math.abs(a[i] - b[i])
        return total.toDouble() / a.size < 3.0
    }

    private fun fingerprint(b: Bitmap): Int {
        val small = Bitmap.createScaledBitmap(b, 24, 6, true)
        val px = IntArray(24 * 6)
        small.getPixels(px, 0, 24, 0, 0, 24, 6)
        small.recycle()
        var hash = 17
        for (p in px) {
            // coarse colour so tiny animation flicker doesn't count as a change
            val r = (p shr 16 and 0xFF) / 32
            val g = (p shr 8 and 0xFF) / 32
            val bl = (p and 0xFF) / 32
            hash = hash * 31 + (r * 64 + g * 8 + bl)
        }
        return hash
    }

    override fun onDestroy() {
        running = false
        worker?.interrupt()
        overlay?.remove()
        display?.release()
        reader?.close()
        projection?.stop()
        thread?.quitSafely()
        super.onDestroy()
    }
}
