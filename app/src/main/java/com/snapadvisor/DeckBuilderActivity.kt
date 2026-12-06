package com.snapadvisor

import android.app.Activity
import android.graphics.Typeface
import android.os.Bundle
import android.text.Editable
import android.text.TextWatcher
import android.view.View
import android.view.ViewGroup
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.BaseAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.ScrollView
import android.widget.TextView
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONArray
import org.json.JSONObject

/** Called from Python while the optimiser runs. */
/** Text in one part of the screen frame being analysed (1080-wide layout units). */
interface TextReader {
    fun read(x0: Double, y0: Double, x1: Double, y1: Double): String
}

interface ProgressListener {
    fun report(text: String)
}

/** Tick the cards you own, then let the simulator look for a stronger deck. */
class DeckBuilderActivity : Activity() {

    companion object {
        private const val KEY_OWNED = "owned"
        const val KEY_DECK_CHANGED = "deck_changed"
    }

    private data class Card(val name: String, val cost: Int, val power: Int, val ability: String,
                            val modelled: Boolean, val starter: Boolean)

    private var cards = listOf<Card>()
    private var shown = listOf<Card>()
    private val owned = HashSet<String>()
    private var suggested: List<String>? = null
    private var running = false

    private lateinit var countLabel: TextView
    private lateinit var listView: ListView
    private lateinit var result: TextView
    private lateinit var useButton: Button
    private lateinit var optimiseButton: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val pad = (12 * resources.displayMetrics.density).toInt()

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad * 2, pad, pad)
        }
        root.addView(TextView(this).apply {
            text = "Deck builder"
            textSize = 24f
            setTypeface(typeface, Typeface.BOLD)
        })
        root.addView(TextView(this).apply {
            text = "Tick every card you own, then tap Optimise. It plays simulated games with " +
                "your deck and with one-card swaps, and keeps swaps that clearly win more. " +
                "Cards marked * have abilities it doesn't model yet."
            textSize = 14f
            setPadding(0, pad / 2, 0, pad / 2)
        })

        val search = EditText(this).apply { hint = "Search cards" }
        root.addView(search, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        countLabel = TextView(this).apply { setPadding(0, pad / 2, 0, pad / 2) }
        root.addView(countLabel)

        listView = ListView(this)
        root.addView(listView, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))

        val buttons = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        buttons.addView(Button(this).apply {
            text = "Tick starters"
            setOnClickListener {
                cards.filter { it.starter }.forEach { owned.add(it.name) }
                refresh()
            }
        }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        optimiseButton = Button(this).apply {
            text = "Optimise"
            setOnClickListener { runOptimiser() }
        }
        buttons.addView(optimiseButton, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        root.addView(buttons)

        result = TextView(this).apply {
            textSize = 14f
            setTextIsSelectable(true)
        }
        val resultScroll = ScrollView(this).apply { addView(result) }
        root.addView(resultScroll, LinearLayout.LayoutParams(MATCH_PARENT, (180 * resources.displayMetrics.density).toInt()))

        useButton = Button(this).apply {
            text = "Use this deck"
            visibility = View.GONE
            setOnClickListener { useSuggested() }
        }
        root.addView(useButton)
        setContentView(root)

        search.addTextChangedListener(object : TextWatcher {
            override fun afterTextChanged(s: Editable?) = filter(s?.toString() ?: "")
            override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
        })

        result.text = "Loading the card list…"
        Thread {
            try {
                val py = python()
                val bridge = py.getModule("bridge")
                val json = JSONArray(bridge.callAttr("card_list", filesDir.absolutePath).toString())
                val loaded = (0 until json.length()).map {
                    val o = json.getJSONObject(it)
                    Card(o.getString("name"), o.getInt("cost"), o.getInt("power"), o.optString("ability"),
                        o.optBoolean("modelled", true), o.optBoolean("starter", false))
                }
                val savedOwned = getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE).getString(KEY_OWNED, null)
                val ownedJson = savedOwned ?: bridge.callAttr("default_owned", MainActivity.deckJson(this)).toString()
                val ownedArr = JSONArray(ownedJson)
                runOnUiThread {
                    cards = loaded
                    for (i in 0 until ownedArr.length()) owned.add(ownedArr.getString(i))
                    result.text = ""
                    filter("")
                }
            } catch (e: Throwable) {
                runOnUiThread { result.text = "Couldn't load the card list: $e" }
            }
        }.start()
    }

    private fun python(): Python {
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        return Python.getInstance()
    }

    private fun filter(q: String) {
        val needle = q.trim().lowercase()
        shown = if (needle.isEmpty()) cards else cards.filter { it.name.lowercase().contains(needle) }
        refresh()
    }

    private fun refresh() {
        countLabel.text = "${owned.size} cards ticked"
        val adapter = listView.adapter as? CardAdapter
        if (adapter == null) listView.adapter = CardAdapter() else adapter.notifyDataSetChanged()
        saveOwned()
    }

    private fun saveOwned() {
        getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE).edit()
            .putString(KEY_OWNED, JSONArray(owned.sorted()).toString()).apply()
    }

    private inner class CardAdapter : BaseAdapter() {
        override fun getCount() = shown.size
        override fun getItem(position: Int) = shown[position]
        override fun getItemId(position: Int) = position.toLong()

        override fun getView(position: Int, convertView: View?, parent: ViewGroup?): View {
            val box = (convertView as? CheckBox) ?: CheckBox(this@DeckBuilderActivity).apply { textSize = 15f }
            val c = shown[position]
            box.setOnCheckedChangeListener(null)
            box.text = "${c.cost} · ${c.name} (${c.power})" + if (c.modelled) "" else " *"
            box.isChecked = c.name in owned
            box.setOnCheckedChangeListener { _, checked ->
                if (checked) owned.add(c.name) else owned.remove(c.name)
                countLabel.text = "${owned.size} cards ticked"
                saveOwned()
            }
            box.setOnLongClickListener {
                result.text = "${c.name} (${c.cost} cost, ${c.power} power)\n" +
                    (c.ability.ifEmpty { "No ability." }) + if (c.modelled) "" else "\n(not modelled yet)"
                true
            }
            return box
        }
    }

    private fun runOptimiser() {
        if (running) return
        if (owned.size < 12) {
            result.text = "Tick at least 12 cards you own."
            return
        }
        running = true
        optimiseButton.isEnabled = false
        useButton.visibility = View.GONE
        result.text = "Starting… this can take a few minutes."
        val ownedJson = JSONArray(owned.sorted()).toString()
        val deckJson = MainActivity.deckJson(this)
        Thread {
            val listener = object : ProgressListener {
                override fun report(text: String) {
                    runOnUiThread { result.text = text }
                }
            }
            val out = try {
                JSONObject(python().getModule("bridge")
                    .callAttr("optimise", ownedJson, deckJson, filesDir.absolutePath, listener).toString())
            } catch (e: Throwable) {
                JSONObject().put("ok", false).put("text", "Couldn't optimise: $e")
            }
            runOnUiThread {
                running = false
                optimiseButton.isEnabled = true
                result.text = out.optString("text")
                val deck = out.optJSONArray("deck")
                if (out.optBoolean("ok") && deck != null) {
                    suggested = (0 until deck.length()).map { deck.getString(it) }
                    useButton.visibility = View.VISIBLE
                }
            }
        }.start()
    }

    private fun useSuggested() {
        val deck = suggested ?: return
        getSharedPreferences(MainActivity.PREFS, MODE_PRIVATE).edit()
            .putString(MainActivity.KEY_DECK, deck.joinToString("\n"))
            .putBoolean(KEY_DECK_CHANGED, true)
            .apply()
        result.text = "Saved as your deck. Build it in Marvel Snap too, then restart the advisor " +
            "(Stop, Start) so it uses the new list."
        useButton.visibility = View.GONE
    }
}
