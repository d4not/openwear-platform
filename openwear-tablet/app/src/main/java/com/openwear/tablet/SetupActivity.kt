package com.openwear.tablet

import android.content.Intent
import android.os.Bundle
import androidx.appcompat.app.AppCompatActivity
import androidx.preference.PreferenceManager
import com.google.android.material.button.MaterialButton
import com.google.android.material.textfield.TextInputEditText

class SetupActivity : AppCompatActivity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val prefs = PreferenceManager.getDefaultSharedPreferences(this)
        val saved = prefs.getString("server_url", null)
        if (!saved.isNullOrBlank()) {
            launchMain(saved)
            return
        }

        setContentView(R.layout.activity_setup)

        val urlInput = findViewById<TextInputEditText>(R.id.serverUrlInput)
        val connectBtn = findViewById<MaterialButton>(R.id.connectButton)

        connectBtn.setOnClickListener {
            val raw = urlInput.text?.toString()?.trim() ?: ""
            if (raw.isEmpty()) {
                urlInput.error = "Required"
                return@setOnClickListener
            }

            val url = normalizeUrl(raw)
            prefs.edit().putString("server_url", url).apply()
            launchMain(url)
        }
    }

    private fun normalizeUrl(raw: String): String {
        var url = raw.trimEnd('/')
        if (!url.startsWith("http://") && !url.startsWith("https://")) {
            url = "http://$url"
        }
        return url
    }

    private fun launchMain(url: String) {
        val intent = Intent(this, MainActivity::class.java)
        intent.putExtra("server_url", url)
        startActivity(intent)
        finish()
    }
}
