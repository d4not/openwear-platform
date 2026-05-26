package com.openwear.tablet

import android.content.Context
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.os.Handler
import android.os.Looper
import android.util.Size
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.face.FaceDetection
import com.google.mlkit.vision.face.FaceDetector
import com.google.mlkit.vision.face.FaceDetectorOptions
import java.io.ByteArrayOutputStream

class FaceTracker(
    private val context: Context,
    private val lifecycleOwner: LifecycleOwner,
    private val onFacePosition: (x: Float, y: Float) -> Unit,
    private val onFaceAppear: () -> Unit,
    private val onFaceDisappear: () -> Unit,
    private val onFaceEmotion: (emotion: String) -> Unit,
    private val onDebugFrame: ((jpeg: ByteArray, metrics: Map<String, Any>) -> Unit)? = null
) {
    companion object {
        private const val FACE_LOST_TIMEOUT_MS = 3000L
        private const val SMOOTHING_KEEP = 0.7f
        private const val SMOOTHING_NEW = 0.3f
        private const val EMOTION_STABILITY_COUNT = 3
        private const val DEBUG_FRAME_INTERVAL_MS = 500L
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private var cameraProvider: ProcessCameraProvider? = null
    private var detector: FaceDetector? = null

    private var smoothX = 0.5f
    private var smoothY = 0.5f
    private var facePresent = false
    private var lastFaceSeenMs = 0L

    private var currentEmotion = "neutral"
    private var candidateEmotion = "neutral"
    private var candidateCount = 0

    private var lastDebugFrameMs = 0L

    fun start() {
        val options = FaceDetectorOptions.Builder()
            .setPerformanceMode(FaceDetectorOptions.PERFORMANCE_MODE_FAST)
            .setClassificationMode(FaceDetectorOptions.CLASSIFICATION_MODE_ALL)
            .setMinFaceSize(0.15f)
            .build()
        detector = FaceDetection.getClient(options)

        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            val provider = future.get()
            cameraProvider = provider
            bindCamera(provider)
        }, ContextCompat.getMainExecutor(context))
    }

    fun stop() {
        cameraProvider?.unbindAll()
        detector?.close()
        detector = null
    }

    private fun bindCamera(provider: ProcessCameraProvider) {
        val cameraSelector = CameraSelector.Builder()
            .requireLensFacing(CameraSelector.LENS_FACING_FRONT)
            .build()

        val analysis = ImageAnalysis.Builder()
            .setTargetResolution(Size(640, 480))
            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
            .build()

        analysis.setAnalyzer(ContextCompat.getMainExecutor(context)) { imageProxy ->
            processImage(imageProxy)
        }

        provider.unbindAll()
        provider.bindToLifecycle(lifecycleOwner, cameraSelector, analysis)
    }

    private fun classifyEmotion(smile: Float, leftEye: Float, rightEye: Float, headY: Float): String {
        val avgEye = (leftEye + rightEye) / 2f
        return when {
            smile > 0.82f -> "greeting"
            avgEye < 0.25f -> "sleep"
            Math.abs(headY) > 28f -> "thinking"
            else -> "neutral"
        }
    }

    private fun updateEmotionSmoothed(newEmotion: String) {
        if (newEmotion == candidateEmotion) {
            candidateCount++
        } else {
            candidateEmotion = newEmotion
            candidateCount = 1
        }
        if (candidateCount >= EMOTION_STABILITY_COUNT && candidateEmotion != currentEmotion) {
            currentEmotion = candidateEmotion
            mainHandler.post { onFaceEmotion(currentEmotion) }
        }
    }

    private fun captureDebugJpeg(imageProxy: ImageProxy): ByteArray? {
        val planes = imageProxy.planes
        if (planes.size < 3) return null
        val yBuffer = planes[0].buffer
        val uBuffer = planes[1].buffer
        val vBuffer = planes[2].buffer
        val ySize = yBuffer.remaining()
        val uSize = uBuffer.remaining()
        val vSize = vBuffer.remaining()
        val nv21 = ByteArray(ySize + uSize + vSize)
        yBuffer.get(nv21, 0, ySize)
        vBuffer.get(nv21, ySize, vSize)
        uBuffer.get(nv21, ySize + vSize, uSize)
        val yuvImage = YuvImage(nv21, ImageFormat.NV21, imageProxy.width, imageProxy.height, null)
        val out = ByteArrayOutputStream()
        yuvImage.compressToJpeg(Rect(0, 0, imageProxy.width, imageProxy.height), 35, out)
        return out.toByteArray()
    }

    @androidx.camera.core.ExperimentalGetImage
    private fun processImage(imageProxy: ImageProxy) {
        val mediaImage = imageProxy.image
        if (mediaImage == null) {
            imageProxy.close()
            return
        }

        val inputImage = InputImage.fromMediaImage(mediaImage, imageProxy.imageInfo.rotationDegrees)
        val det = detector
        if (det == null) {
            imageProxy.close()
            return
        }

        val now = System.currentTimeMillis()
        val shouldCaptureDebug = onDebugFrame != null && (now - lastDebugFrameMs >= DEBUG_FRAME_INTERVAL_MS)
        var debugJpeg: ByteArray? = null
        if (shouldCaptureDebug) {
            debugJpeg = captureDebugJpeg(imageProxy)
        }

        det.process(inputImage)
            .addOnSuccessListener { faces ->
                if (faces.isNotEmpty()) {
                    val face = faces.maxByOrNull { it.boundingBox.width() * it.boundingBox.height() }!!
                    val bounds = face.boundingBox

                    val centerX = (bounds.left + bounds.right) / 2f
                    val centerY = (bounds.top + bounds.bottom) / 2f
                    val imgW = inputImage.width.toFloat()
                    val imgH = inputImage.height.toFloat()

                    val normX = 1f - (centerX / imgW).coerceIn(0f, 1f)
                    val normY = (centerY / imgH).coerceIn(0f, 1f)

                    smoothX = smoothX * SMOOTHING_KEEP + normX * SMOOTHING_NEW
                    smoothY = smoothY * SMOOTHING_KEEP + normY * SMOOTHING_NEW

                    if (!facePresent) {
                        facePresent = true
                        mainHandler.post { onFaceAppear() }
                    }
                    lastFaceSeenMs = System.currentTimeMillis()
                    mainHandler.post { onFacePosition(smoothX, smoothY) }

                    val smile = face.smilingProbability ?: 0f
                    val leftEye = face.leftEyeOpenProbability ?: 0f
                    val rightEye = face.rightEyeOpenProbability ?: 0f
                    val headY = face.headEulerAngleY

                    val emotion = classifyEmotion(smile, leftEye, rightEye, headY)
                    updateEmotionSmoothed(emotion)

                    if (shouldCaptureDebug && debugJpeg != null) {
                        lastDebugFrameMs = System.currentTimeMillis()
                        val metrics = mapOf<String, Any>(
                            "smile" to smile,
                            "leftEye" to leftEye,
                            "rightEye" to rightEye,
                            "headY" to headY,
                            "emotion" to emotion,
                            "facePresent" to true
                        )
                        onDebugFrame?.invoke(debugJpeg, metrics)
                    }
                } else {
                    if (shouldCaptureDebug && debugJpeg != null) {
                        lastDebugFrameMs = System.currentTimeMillis()
                        val metrics = mapOf<String, Any>(
                            "smile" to 0f,
                            "leftEye" to 0f,
                            "rightEye" to 0f,
                            "headY" to 0f,
                            "emotion" to "none",
                            "facePresent" to false
                        )
                        onDebugFrame?.invoke(debugJpeg, metrics)
                    }
                    checkFaceLost()
                }
            }
            .addOnFailureListener {
                // Silently ignore detection errors
            }
            .addOnCompleteListener {
                imageProxy.close()
            }
    }

    private fun checkFaceLost() {
        if (facePresent && System.currentTimeMillis() - lastFaceSeenMs > FACE_LOST_TIMEOUT_MS) {
            facePresent = false
            smoothX = 0.5f
            smoothY = 0.5f
            currentEmotion = "neutral"
            candidateEmotion = "neutral"
            candidateCount = 0
            mainHandler.post {
                onFaceDisappear()
                onFacePosition(0.5f, 0.5f)
            }
        }
    }
}
