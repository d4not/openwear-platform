package com.openwear.tablet

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Base64
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.preference.PreferenceManager
import org.json.JSONObject

class MainActivity : AppCompatActivity() {

    companion object {
        private const val CAMERA_REQUEST_CODE = 100
    }

    private lateinit var webView: WebView
    private var faceTracker: FaceTracker? = null
    private val handler = Handler(Looper.getMainLooper())
    private var serverUrl: String? = null

    @Volatile
    private var serverOverrideActive = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContentView(R.layout.activity_main)
        setupImmersiveMode()

        webView = findViewById(R.id.webView)
        setupWebView()

        serverUrl = intent.getStringExtra("server_url")
            ?: PreferenceManager.getDefaultSharedPreferences(this).getString("server_url", null)

        if (serverUrl.isNullOrBlank()) {
            startActivity(Intent(this, SetupActivity::class.java))
            finish()
            return
        }

        webView.loadUrl("$serverUrl/display")
    }

    private fun setupImmersiveMode() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.insetsController?.let {
                it.hide(WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars())
                it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = (
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                    or View.SYSTEM_UI_FLAG_FULLSCREEN
                    or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                    or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                    or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                    or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                )
        }
    }

    private fun setupWebView() {
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            mediaPlaybackRequiresUserGesture = false
            allowFileAccess = false
            allowContentAccess = false
        }

        webView.webChromeClient = WebChromeClient()

        webView.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                requestCameraAndStartTracking()
            }
        }

        webView.addJavascriptInterface(object {
            @JavascriptInterface
            fun onServerEmotion(active: Boolean) {
                serverOverrideActive = active
            }
        }, "AndroidBridge")
    }

    private fun requestCameraAndStartTracking() {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA)
            == PackageManager.PERMISSION_GRANTED
        ) {
            startFaceTracker()
        } else {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), CAMERA_REQUEST_CODE)
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == CAMERA_REQUEST_CODE &&
            grantResults.isNotEmpty() &&
            grantResults[0] == PackageManager.PERMISSION_GRANTED
        ) {
            startFaceTracker()
        }
    }

    private fun startFaceTracker() {
        if (faceTracker != null) return

        faceTracker = FaceTracker(
            context = this,
            lifecycleOwner = this,
            onFacePosition = { x, y ->
                webView.evaluateJavascript("window.faceLookAt($x, $y)", null)
            },
            onFaceAppear = {
                // Let the emotion classifier set the appropriate emotion
            },
            onFaceDisappear = {
                if (!serverOverrideActive) {
                    webView.evaluateJavascript("window.faceSetEmotion('neutral')", null)
                }
            },
            onFaceEmotion = { emotion ->
                if (!serverOverrideActive) {
                    webView.evaluateJavascript("window.faceSetEmotion('$emotion')", null)
                }
            },
            onDebugFrame = { jpeg, metrics ->
                sendDebugFrame(jpeg, metrics)
            }
        )
        faceTracker?.start()
    }

    private fun sendDebugFrame(jpeg: ByteArray, metrics: Map<String, Any>) {
        val b64 = Base64.encodeToString(jpeg, Base64.NO_WRAP)
        val metricsJson = JSONObject(metrics).toString()
        handler.post {
            webView.evaluateJavascript(
                "window.faceDebugData && window.faceDebugData('$b64', '$metricsJson')",
                null
            )
        }
    }

    override fun onDestroy() {
        faceTracker?.stop()
        faceTracker = null
        webView.destroy()
        super.onDestroy()
    }

    @Deprecated("Use OnBackPressedCallback")
    override fun onBackPressed() {
        PreferenceManager.getDefaultSharedPreferences(this)
            .edit().remove("server_url").apply()
        startActivity(Intent(this, SetupActivity::class.java))
        finish()
    }
}
