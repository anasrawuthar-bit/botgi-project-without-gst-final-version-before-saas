package com.corezyn.zyndesk

import android.content.ContentValues
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.pdf.PdfRenderer
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.ParcelFileDescriptor
import android.provider.MediaStore
import android.webkit.MimeTypeMap
import androidx.core.content.FileProvider
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import java.io.ByteArrayOutputStream
import java.io.File
import kotlin.math.max

class MainActivity : FlutterActivity() {
    private val INSTALLER_CHANNEL = "com.corezyn.zyndesk/app_installer"
    private val DOC_VIEWER_CHANNEL = "com.corezyn.zyndesk/doc_viewer"

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)

        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, INSTALLER_CHANNEL).setMethodCallHandler { call, result ->
            if (call.method == "installApk") {
                val filePath = call.argument<String>("filePath")
                if (filePath != null) {
                    try {
                        val file = File(filePath)
                        if (!file.exists()) {
                            result.error("FILE_NOT_FOUND", "APK file does not exist at $filePath", null)
                            return@setMethodCallHandler
                        }

                        val intent = Intent(Intent.ACTION_VIEW)
                        val uri: Uri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                            FileProvider.getUriForFile(
                                this,
                                "${applicationContext.packageName}.fileprovider",
                                file
                            )
                        } else {
                            Uri.fromFile(file)
                        }

                        intent.setDataAndType(uri, "application/vnd.android.package-archive")
                        intent.flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION
                        startActivity(intent)
                        result.success(true)
                    } catch (e: Exception) {
                        result.error("INSTALL_ERROR", e.message, null)
                    }
                } else {
                    result.error("INVALID_ARG", "filePath is null", null)
                }
            } else {
                result.notImplemented()
            }
        }

        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, DOC_VIEWER_CHANNEL).setMethodCallHandler { call, result ->
            when (call.method) {
                "getPdfPageCount" -> {
                    val filePath = call.argument<String>("filePath")
                    if (filePath.isNullOrBlank()) {
                        result.error("INVALID_ARG", "filePath is required", null)
                        return@setMethodCallHandler
                    }
                    Thread {
                        try {
                            val file = File(filePath)
                            if (!file.exists()) {
                                runOnUiThread { result.error("FILE_NOT_FOUND", "File does not exist", null) }
                                return@Thread
                            }
                            ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY).use { fd ->
                                PdfRenderer(fd).use { renderer ->
                                    val count = renderer.pageCount
                                    runOnUiThread { result.success(count) }
                                }
                            }
                        } catch (e: Exception) {
                            runOnUiThread { result.error("PDF_ERROR", e.message, null) }
                        }
                    }.start()
                }

                "renderPdfPage" -> {
                    val filePath = call.argument<String>("filePath")
                    val pageIndex = call.argument<Int>("pageIndex") ?: 0
                    val targetWidth = max(call.argument<Int>("width") ?: 1080, 320)
                    if (filePath.isNullOrBlank()) {
                        result.error("INVALID_ARG", "filePath is required", null)
                        return@setMethodCallHandler
                    }
                    Thread {
                        try {
                            val file = File(filePath)
                            if (!file.exists()) {
                                runOnUiThread { result.error("FILE_NOT_FOUND", "File does not exist", null) }
                                return@Thread
                            }
                            ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY).use { fd ->
                                PdfRenderer(fd).use { renderer ->
                                    if (pageIndex < 0 || pageIndex >= renderer.pageCount) {
                                        runOnUiThread { result.error("INDEX_OUT_OF_RANGE", "Invalid PDF page index", null) }
                                        return@Thread
                                    }
                                    renderer.openPage(pageIndex).use { page ->
                                        val ratio = page.height.toFloat() / max(page.width, 1).toFloat()
                                        val renderW = targetWidth
                                        val renderH = max((targetWidth * ratio).toInt(), 1)
                                        val bitmap = Bitmap.createBitmap(renderW, renderH, Bitmap.Config.ARGB_8888)
                                        Canvas(bitmap).drawColor(Color.WHITE)
                                        page.render(bitmap, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)

                                        val out = ByteArrayOutputStream()
                                        bitmap.compress(Bitmap.CompressFormat.PNG, 95, out)
                                        val bytes = out.toByteArray()
                                        bitmap.recycle()
                                        runOnUiThread { result.success(bytes) }
                                    }
                                }
                            }
                        } catch (e: Exception) {
                            runOnUiThread { result.error("PDF_RENDER_ERROR", e.message, null) }
                        }
                    }.start()
                }

                "openWithSystemApp" -> {
                    val filePath = call.argument<String>("filePath")
                    val explicitMime = call.argument<String>("mimeType")
                    if (filePath.isNullOrBlank()) {
                        result.error("INVALID_ARG", "filePath is required", null)
                        return@setMethodCallHandler
                    }
                    try {
                        val file = File(filePath)
                        if (!file.exists()) {
                            result.error("FILE_NOT_FOUND", "File does not exist", null)
                            return@setMethodCallHandler
                        }
                        val ext = file.extension.lowercase()
                        val detectedMime = explicitMime
                            ?: MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)
                            ?: "*/*"
                        val uri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                            FileProvider.getUriForFile(
                                this,
                                "${applicationContext.packageName}.fileprovider",
                                file
                            )
                        } else {
                            Uri.fromFile(file)
                        }
                        val intent = Intent(Intent.ACTION_VIEW).apply {
                            setDataAndType(uri, detectedMime)
                            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION
                        }
                        startActivity(Intent.createChooser(intent, "Open document"))
                        result.success(true)
                    } catch (e: Exception) {
                        result.error("OPEN_FILE_ERROR", e.message, null)
                    }
                }

                "shareFile" -> {
                    val filePath = call.argument<String>("filePath")
                    val explicitMime = call.argument<String>("mimeType")
                    val shareTitle = call.argument<String>("title") ?: "Share file"
                    if (filePath.isNullOrBlank()) {
                        result.error("INVALID_ARG", "filePath is required", null)
                        return@setMethodCallHandler
                    }
                    try {
                        val file = File(filePath)
                        if (!file.exists()) {
                            result.error("FILE_NOT_FOUND", "File does not exist", null)
                            return@setMethodCallHandler
                        }
                        val ext = file.extension.lowercase()
                        val detectedMime = explicitMime
                            ?: MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)
                            ?: "*/*"
                        val uri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                            FileProvider.getUriForFile(
                                this,
                                "${applicationContext.packageName}.fileprovider",
                                file
                            )
                        } else {
                            Uri.fromFile(file)
                        }
                        val intent = Intent(Intent.ACTION_SEND).apply {
                            type = detectedMime
                            putExtra(Intent.EXTRA_STREAM, uri)
                            flags = Intent.FLAG_GRANT_READ_URI_PERMISSION
                        }
                        startActivity(Intent.createChooser(intent, shareTitle))
                        result.success(true)
                    } catch (e: Exception) {
                        result.error("SHARE_ERROR", e.message, null)
                    }
                }

                "saveImageToGallery" -> {
                    val filePath = call.argument<String>("filePath")
                    val fileName = call.argument<String>("fileName") ?: "zyndesk_${System.currentTimeMillis()}.jpg"
                    if (filePath.isNullOrBlank()) {
                        result.error("INVALID_ARG", "filePath is required", null)
                        return@setMethodCallHandler
                    }
                    Thread {
                        try {
                            val srcFile = File(filePath)
                            if (!srcFile.exists()) {
                                runOnUiThread { result.error("FILE_NOT_FOUND", "Image file does not exist", null) }
                                return@Thread
                            }
                            val ext = srcFile.extension.lowercase()
                            val mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext) ?: "image/jpeg"
                            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                                val values = ContentValues().apply {
                                    put(MediaStore.Images.Media.DISPLAY_NAME, fileName)
                                    put(MediaStore.Images.Media.MIME_TYPE, mime)
                                    put(MediaStore.Images.Media.RELATIVE_PATH, Environment.DIRECTORY_PICTURES + "/ZynDesk")
                                    put(MediaStore.Images.Media.IS_PENDING, 1)
                                }
                                val uri = contentResolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
                                if (uri == null) {
                                    runOnUiThread { result.error("SAVE_ERROR", "Could not create MediaStore entry", null) }
                                    return@Thread
                                }
                                contentResolver.openOutputStream(uri)?.use { out ->
                                    srcFile.inputStream().use { inp -> inp.copyTo(out) }
                                }
                                values.clear()
                                values.put(MediaStore.Images.Media.IS_PENDING, 0)
                                contentResolver.update(uri, values, null, null)
                                runOnUiThread { result.success(true) }
                            } else {
                                val picturesDir = File(
                                    Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_PICTURES),
                                    "ZynDesk"
                                )
                                if (!picturesDir.exists()) picturesDir.mkdirs()
                                val dstFile = File(picturesDir, fileName)
                                srcFile.copyTo(dstFile, overwrite = true)
                                MediaScannerConnection.scanFile(this, arrayOf(dstFile.absolutePath), arrayOf(mime), null)
                                runOnUiThread { result.success(true) }
                            }
                        } catch (e: Exception) {
                            runOnUiThread { result.error("SAVE_GALLERY_ERROR", e.message, null) }
                        }
                    }.start()
                }

                else -> result.notImplemented()
            }
        }
    }
}
