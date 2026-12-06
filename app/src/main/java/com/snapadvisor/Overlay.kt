package com.snapadvisor

import android.content.Context
import android.graphics.PixelFormat
import android.graphics.Rect
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.DisplayMetrics
import android.text.TextUtils
import android.view.Gravity
import android.view.MotionEvent
import android.view.WindowManager
import android.widget.TextView
import kotlin.math.abs

/**
 * The floating advice bubble. Tap for details, tap again (or wait) to close them.
 *
 * The screen recording sees the bubble too, so while it's small it stays in the
 * strip at the top of the screen (player names and avatars), which the reader
 * never looks at; it can be dragged sideways. While the details are open the
 * advisor pauses reading; they close by themselves after 15 seconds, or as soon
 * as the End Turn button changes (a new turn).
 */
class Overlay(private val ctx: Context) {
    private val PURPLE = 0xFF8A5CFF.toInt()

    private val wm = ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private val main = Handler(Looper.getMainLooper())
    private val density = ctx.resources.displayMetrics.density
    private var shortText = "Snap Advisor: watching…"
    private var longText = ""
    private var shown = false
    private val autoClose = Runnable { collapse() }

    /** True while the details are open; the capture service doesn't read frames then. */
    @Volatile
    var expanded = false
        private set

    /** Bottom of the top strip, in screen pixels (440 px on a 1080x2316 screen, scaled). */
    private val topStrip: Int = run {
        val bounds: Rect = if (Build.VERSION.SDK_INT >= 30) {
            wm.maximumWindowMetrics.bounds
        } else {
            val m = DisplayMetrics()
            @Suppress("DEPRECATION") wm.defaultDisplay.getRealMetrics(m)
            Rect(0, 0, m.widthPixels, m.heightPixels)
        }
        val s = bounds.width() / 1080f
        val dy = (bounds.height() / s - 2316f) / 2f
        ((430f + dy) * s).toInt()
    }

    private val view = TextView(ctx).apply {
        setTextColor(0xFFFFFFFF.toInt())
        textSize = 13f
        val p = (8 * density).toInt()
        setPadding(p, p, p, p)
        maxWidth = (140 * density).toInt()
        background = GradientDrawable().apply {
            setColor(0xEE1B1036.toInt())
            cornerRadius = 12 * density
            setStroke((2 * density).toInt(), PURPLE)
        }
        text = shortText
    }

    private val params = WindowManager.LayoutParams(
        WindowManager.LayoutParams.WRAP_CONTENT,
        WindowManager.LayoutParams.WRAP_CONTENT,
        WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
        PixelFormat.TRANSLUCENT
    ).apply {
        gravity = Gravity.TOP or Gravity.START
        x = (4 * density).toInt()
        y = (4 * density).toInt()
    }

    init {
        var downX = 0f
        var downY = 0f
        var startX = 0
        var startY = 0
        var moved = false
        view.setOnTouchListener { _, e ->
            when (e.action) {
                MotionEvent.ACTION_DOWN -> {
                    downX = e.rawX; downY = e.rawY; startX = params.x; startY = params.y; moved = false
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = e.rawX - downX
                    val dy = e.rawY - downY
                    if (abs(dx) > 10 || abs(dy) > 10) moved = true
                    if (moved) {
                        params.x = (startX + dx.toInt()).coerceAtLeast(0)
                        params.y = if (expanded) startY + dy.toInt() else clampY(startY + dy.toInt())
                        if (shown) wm.updateViewLayout(view, params)
                    }
                }
                MotionEvent.ACTION_UP -> if (!moved) {
                    if (expanded) collapse() else expand()
                }
            }
            true
        }
    }

    private fun clampY(y: Int): Int {
        val maxY = (topStrip - view.height).coerceAtLeast(0)
        return y.coerceIn(0, maxY)
    }

    /** Lines the closed bubble may have: it must stay in the top strip, above the
     *  opponent's cards, which the advisor reads off the screen (the bubble is in the
     *  screen it reads). Longer advice ends in "…"; the details have all of it. */
    private fun collapsedLines(): Int {
        val pad = 2 * (8 * density) + 2 * (3 * density) + 4 * density
        val room = topStrip - pad
        return (room / view.lineHeight).toInt().coerceAtLeast(3)
    }

    private fun expand() {
        if (longText.isEmpty()) return
        expanded = true
        view.maxLines = Int.MAX_VALUE
        view.ellipsize = null
        view.maxWidth = (320 * density).toInt()
        view.text = longText
        main.removeCallbacks(autoClose)
        main.postDelayed(autoClose, 15_000)
    }

    /** Close the details (a new turn has started: the advisor needs to see the board). */
    fun closeDetails() = main.post {
        if (expanded) collapse()
    }

    private fun collapse() {
        main.removeCallbacks(autoClose)
        view.maxWidth = (140 * density).toInt()
        view.maxLines = collapsedLines()
        view.ellipsize = TextUtils.TruncateAt.END
        view.text = shortText
        expanded = false
        // back into the top strip once the size has settled
        view.post {
            params.y = clampY(params.y)
            if (shown) wm.updateViewLayout(view, params)
        }
    }

    fun show() = main.post {
        if (!shown) {
            wm.addView(view, params)
            shown = true
        }
    }

    fun setAdvice(short: String, long: String) = main.post {
        shortText = short
        longText = long
        // Green edge: the reading checks out, safe to follow. Amber: check what it says first.
        frame(if (short.startsWith("⚠")) 0xFFFFA000.toInt() else if (short.contains("✓")) 0xFF2ECC71.toInt() else PURPLE)
        collapse()
    }

    fun setStatus(text: String) = main.post {
        shortText = text
        longText = ""
        frame(PURPLE)
        collapse()
    }

    private fun frame(color: Int) {
        (view.background as? GradientDrawable)?.setStroke((3 * density).toInt(), color)
    }

    fun remove() = main.post {
        main.removeCallbacks(autoClose)
        if (shown) {
            wm.removeView(view)
            shown = false
        }
    }
}
