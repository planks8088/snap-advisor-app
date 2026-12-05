package com.snapadvisor

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONArray

class MainActivity : Activity() {

    companion object {
        const val PREFS = "snap_advisor"
        const val KEY_DECK = "deck"
        const val KEY_SAVE_SHOTS = "save_shots"
        private const val REQ_CAPTURE = 1
        val DEFAULT_DECK = listOf(
            "Hawkeye", "Quicksilver", "Misty Knight", "Nightcrawler", "Medusa", "Star-Lord",
            "Shocker", "Cyclops", "The Thing", "Iron Man", "Gamora", "Hulk"
        )

        fun loadDeck(ctx: Context): List<String> {
            val saved = ctx.getSharedPreferences(PREFS, MODE_PRIVATE).getString(KEY_DECK, null)
                ?: return DEFAULT_DECK
            return saved.lines().map { it.trim() }.filter { it.isNotEmpty() }
        }

        fun deckJson(ctx: Context): String = JSONArray(loadDeck(ctx)).toString()
    }

    private lateinit var deckEdit: EditText
    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val pad = (16 * resources.displayMetrics.density).toInt()

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad * 2, pad, pad)
        }
        root.addView(TextView(this).apply {
            text = "Snap Advisor"
            textSize = 26f
            setTypeface(typeface, Typeface.BOLD)
        })
        root.addView(TextView(this).apply {
            text = "Tap Start, allow the screen recording (choose \"Entire screen\"), then open " +
                "Marvel Snap. At the start of each turn the bubble shows the best play. " +
                "Tap the bubble for details, drag it to move it."
            textSize = 15f
            setPadding(0, pad / 2, 0, pad)
        })
        root.addView(TextView(this).apply {
            text = "Your deck (one card per line):"
            setTypeface(typeface, Typeface.BOLD)
        })
        deckEdit = EditText(this).apply {
            setText(loadDeck(this@MainActivity).joinToString("\n"))
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE
            gravity = Gravity.TOP
            minLines = 6
        }
        root.addView(deckEdit, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        val buttons = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        buttons.addView(Button(this).apply {
            text = "Start"
            setOnClickListener { start() }
        }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        buttons.addView(Button(this).apply {
            text = "Stop"
            setOnClickListener {
                stopService(Intent(this@MainActivity, CaptureService::class.java))
                status.text = "Stopped."
            }
        }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        root.addView(buttons)
        root.addView(Button(this).apply {
            text = "Deck builder"
            setOnClickListener {
                getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putString(KEY_DECK, deckEdit.text.toString()).apply()
                startActivity(Intent(this@MainActivity, DeckBuilderActivity::class.java))
            }
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        root.addView(Button(this).apply {
            text = "Track record"
            setOnClickListener { showTrackRecord() }
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        root.addView(CheckBox(this).apply {
            text = "Save a screenshot at the start of each turn (in Pictures/SnapAdvisor) " +
                "so you can send them to improve the screen reading"
            isChecked = getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean(KEY_SAVE_SHOTS, false)
            setOnCheckedChangeListener { _, checked ->
                getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean(KEY_SAVE_SHOTS, checked).apply()
            }
        })

        status = TextView(this).apply {
            textSize = 14f
            setPadding(0, pad, 0, 0)
        }
        root.addView(status)
        setContentView(ScrollView(this).apply { addView(root) })

        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 2)
        }
    }

    /** How the win chances it showed compared with your results. */
    private fun showTrackRecord() {
        val text = try {
            if (!Python.isStarted()) Python.start(AndroidPlatform(this))
            Python.getInstance().getModule("bridge")
                .callAttr("track_record", filesDir.absolutePath).toString()
        } catch (e: Throwable) {
            "Couldn't read the track record: $e"
        }
        AlertDialog.Builder(this)
            .setTitle("Track record")
            .setMessage(text)
            .setPositiveButton("OK", null)
            .show()
    }

    override fun onResume() {
        super.onResume()
        val prefs = getSharedPreferences(PREFS, MODE_PRIVATE)
        if (prefs.getBoolean(DeckBuilderActivity.KEY_DECK_CHANGED, false)) {
            deckEdit.setText(loadDeck(this).joinToString("\n"))
            prefs.edit().putBoolean(DeckBuilderActivity.KEY_DECK_CHANGED, false).apply()
        }
        status.text = when {
            CaptureService.running -> "Running. Switch to Marvel Snap."
            !Settings.canDrawOverlays(this) -> "Needs permission to show the advice bubble over other apps. Tap Start."
            else -> "Ready."
        }
    }

    private fun start() {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
            .putString(KEY_DECK, deckEdit.text.toString()).apply()
        if (!Settings.canDrawOverlays(this)) {
            Toast.makeText(this, "Turn on \"Allow display over other apps\" for Snap Advisor, then come back.",
                Toast.LENGTH_LONG).show()
            startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
            return
        }
        val mpm = getSystemService(MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        @Suppress("DEPRECATION")
        startActivityForResult(mpm.createScreenCaptureIntent(), REQ_CAPTURE)
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQ_CAPTURE) return
        if (resultCode != RESULT_OK || data == null) {
            status.text = "Screen recording wasn't allowed, so the advisor can't see the game."
            return
        }
        val intent = Intent(this, CaptureService::class.java)
            .putExtra(CaptureService.EXTRA_CODE, resultCode)
            .putExtra(CaptureService.EXTRA_DATA, data)
        startForegroundService(intent)
        status.text = "Running. Switch to Marvel Snap."
        moveTaskToBack(true)
    }
}
