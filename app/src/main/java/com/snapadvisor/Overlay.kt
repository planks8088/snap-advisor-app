package com.snapadvisor

import android.content.Context
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.MotionEvent
import android.view.WindowManager
import android.widget.TextView
import kotlin.math.abs

/** The floating advice bubble. Tap to show details, drag to move. */
class Overlay(private val ctx: Context) {
    private val wm = ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private val main = Handler(Looper.getMainLooper())
    private val density = ctx.resources.displayMetrics.density
    private var shortText = "Snap Advisor: watching…"
    private var longText = ""
    private var expanded = false
    private var shown = false

    private val view = TextView(ctx).apply {
        setTextColor(0xFFFFFFFF.toInt())
        textSize = 14f
        val p = (10 * density).toInt()
        setPadding(p, p, p, p)
        maxWidth = (300 * density).toInt()
        background = GradientDrawable().apply {
            setColor(0xDD1B1036.toInt())
            cornerRadius = 14 * density
            setStroke((2 * density).toInt(), 0xFF8A5CFF.toInt())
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
        x = (12 * density).toInt()
        y = (90 * density).toInt()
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
                        params.x = startX + dx.toInt()
                        params.y = startY + dy.toInt()
                        if (shown) wm.updateViewLayout(view, params)
                    }
                }
                MotionEvent.ACTION_UP -> if (!moved) {
                    expanded = !expanded
                    render()
                }
            }
            true
        }
    }

    private fun render() {
        view.text = if (expanded && longText.isNotEmpty()) longText else shortText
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
        expanded = false
        render()
    }

    fun setStatus(text: String) = main.post {
        shortText = text
        longText = ""
        expanded = false
        render()
    }

    fun remove() = main.post {
        if (shown) {
            wm.removeView(view)
            shown = false
        }
    }
}
