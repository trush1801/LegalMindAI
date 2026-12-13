// ============================================================
// Upload Middleware — Multer Configuration
// Handles file validation before saving to disk
// ============================================================
const multer   = require('multer');
const path     = require('path');
const fs       = require('fs');
const mongoose = require('mongoose');
const { v4: uuidv4 } = require('uuid');
const config   = require('../config/env');
const PlatformSettings = require('../models/PlatformSettings.model');

// ── Allowed file types ────────────────────────────────────
const ALLOWED_MIME_TYPES = {
  'application/pdf': 'pdf',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
  'text/plain': 'txt',
};

const ALLOWED_EXTENSIONS = ['.pdf', '.docx', '.txt'];

// Default max file size aligned with PlatformSettings.model.js (25MB)
const DEFAULT_MAX_UPLOAD_SIZE_MB = 25;
const MAX_FILE_SIZE = DEFAULT_MAX_UPLOAD_SIZE_MB * 1024 * 1024;

// ── Path Containment Helper ───────────────────────────────
const isInsideStorageDir = (targetPath) => {
  if (!targetPath) return false;
  const resolvedBase = path.resolve(config.STORAGE_DIR);
  const resolvedTarget = path.resolve(targetPath);
  const rel = path.relative(resolvedBase, resolvedTarget);
  return !rel.startsWith('..') && !path.isAbsolute(rel) && rel.length > 0;
};

// ── Safe Temp Upload Cleanup ──────────────────────────────
const cleanupTempFile = (filePath) => {
  try {
    if (!filePath) return;
    const resolved = path.resolve(filePath);
    if (isInsideStorageDir(resolved) && fs.existsSync(resolved)) {
      fs.unlinkSync(resolved);
    }
  } catch {
    // Non-fatal cleanup guard
  }
};

// ── Resolve Authoritative Upload Limit (MB) ───────────────
const resolveMaxUploadSizeMB = async () => {
  try {
    if (mongoose.connection.readyState === 1) {
      const settings = await PlatformSettings.findOne().select('maxUploadSizeMB').lean();
      const val = Number(settings?.maxUploadSizeMB);
      if (Number.isFinite(val) && val >= 5 && val <= 100) {
        return Math.floor(val);
      }
    }
  } catch {
    // Fallback cleanly when DB unavailable
  }
  return DEFAULT_MAX_UPLOAD_SIZE_MB;
};

// ── Validate Uploaded File Binary/Text Signature ──────────
const validateUploadedFileContent = (file) => {
  if (!file?.path || !fs.existsSync(file.path)) {
    return { valid: false, code: 'NO_FILE', message: 'Uploaded file missing on disk.' };
  }
  const stat = fs.statSync(file.path);
  if (stat.size <= 0) {
    return { valid: false, code: 'EMPTY_FILE', message: 'Uploaded file cannot be empty (0 bytes).' };
  }

  const ext = path.extname(file.originalname || '').toLowerCase();
  const sampleSize = Math.min(stat.size, 4096);
  const buffer = Buffer.alloc(sampleSize);
  const fd = fs.openSync(file.path, 'r');
  try {
    fs.readSync(fd, buffer, 0, sampleSize, 0);
  } finally {
    fs.closeSync(fd);
  }

  if (ext === '.pdf') {
    const header = buffer.subarray(0, Math.min(sampleSize, 1024)).toString('latin1');
    if (!header.includes('%PDF-')) {
      return { valid: false, code: 'INVALID_FILE_CONTENT', message: 'File does not contain a valid PDF header signature.' };
    }
  } else if (ext === '.docx') {
    const isZip = sampleSize >= 4 && buffer[0] === 0x50 && buffer[1] === 0x4b
      && [0x03, 0x05, 0x07].includes(buffer[2]) && [0x04, 0x06, 0x08].includes(buffer[3]);
    if (!isZip) {
      return { valid: false, code: 'INVALID_FILE_CONTENT', message: 'File does not contain a valid DOCX (ZIP) signature.' };
    }
  } else if (ext === '.txt') {
    if (buffer.includes(0x00)) {
      return { valid: false, code: 'INVALID_FILE_CONTENT', message: 'Plain text upload appears to contain binary data.' };
    }
  }

  return { valid: true };
};

// ── Ensure storage directory exists ──────────────────────
const getStorageDir = () => {
  const storageDir = config.STORAGE_DIR;
  if (!fs.existsSync(storageDir)) {
    fs.mkdirSync(storageDir, { recursive: true });
  }
  return storageDir;
};

// ── Multer Storage Configuration ──────────────────────────
const storage = multer.diskStorage({
  destination: (req, file, cb) => {
    const storageDir = getStorageDir();

    // Create user-specific subfolder safely
    const safeUserId = String(req.user._id).replace(/[^a-zA-Z0-9_-]/g, '');
    const userDir = path.join(storageDir, safeUserId);
    if (!fs.existsSync(userDir)) {
      fs.mkdirSync(userDir, { recursive: true });
    }

    cb(null, userDir);
  },

  filename: (req, file, cb) => {
    // Generate unique filename: uuid + original extension
    const ext          = path.extname(file.originalname).toLowerCase();
    const uniqueName   = `${uuidv4()}${ext}`;
    cb(null, uniqueName);
  },
});

// ── File Filter ───────────────────────────────────────────
const fileFilter = (req, file, cb) => {
  const ext      = path.extname(file.originalname).toLowerCase();
  const mimeType = file.mimetype;

  // Check both extension AND mime type
  const validMime = Object.keys(ALLOWED_MIME_TYPES).includes(mimeType);
  const validExt  = ALLOWED_EXTENSIONS.includes(ext);

  if (!validMime || !validExt) {
    const error = new Error(
      `Invalid file type. Only PDF, DOCX, and TXT files are allowed. ` +
      `Received: ${file.originalname} (${mimeType})`
    );
    error.code = 'INVALID_FILE_TYPE';
    return cb(error, false);
  }

  cb(null, true);
};

// ── Single File Upload Handler ─────────────────────────────
// Wraps multer with authoritative PlatformSettings upload limits & content validation
const uploadSingle = async (req, res, next) => {
  const maxUploadSizeMB = await resolveMaxUploadSizeMB();
  const limitBytes = maxUploadSizeMB * 1024 * 1024;

  const uploader = multer({
    storage,
    fileFilter,
    limits: {
      fileSize: limitBytes,
      files: 1,
    },
  }).single('document');

  uploader(req, res, (err) => {
    if (err) {
      if (req.file?.path) cleanupTempFile(req.file.path);

      // File type error (from fileFilter)
      if (err.code === 'INVALID_FILE_TYPE') {
        return res.status(400).json({
          success: false,
          error: {
            code:    'INVALID_FILE_TYPE',
            message: err.message,
          },
        });
      }

      // File too large
      if (err.code === 'LIMIT_FILE_SIZE') {
        return res.status(400).json({
          success: false,
          error: {
            code:    'FILE_TOO_LARGE',
            message: `File size exceeds the ${maxUploadSizeMB}MB limit.`,
          },
        });
      }

      // No file provided
      if (err.code === 'LIMIT_UNEXPECTED_FILE') {
        return res.status(400).json({
          success: false,
          error: {
            code:    'UNEXPECTED_FILE',
            message: `Unexpected field name. Use "document" as the form field name.`,
          },
        });
      }

      // Generic multer error
      return res.status(400).json({
        success: false,
        error: {
          code:    'UPLOAD_ERROR',
          message: err.message || 'File upload failed.',
        },
      });
    }

    if (req.file) {
      const contentCheck = validateUploadedFileContent(req.file);
      if (!contentCheck.valid) {
        cleanupTempFile(req.file.path);
        req.file = undefined;
        return res.status(400).json({
          success: false,
          error: {
            code:    contentCheck.code,
            message: contentCheck.message,
          },
        });
      }
    }

    return next();
  });
};

// ── Validate File Was Provided ─────────────────────────────
const requireFile = (req, res, next) => {
  if (!req.file) {
    return res.status(400).json({
      success: false,
      error: {
        code:    'NO_FILE',
        message: 'No file provided. Please upload a PDF, DOCX, or TXT file.',
      },
    });
  }
  next();
};

// ── Get Format from MIME ───────────────────────────────────
const getFormatFromMime = (mimeType) => {
  return ALLOWED_MIME_TYPES[mimeType] || 'unknown';
};

module.exports = {
  uploadSingle,
  requireFile,
  getFormatFromMime,
  resolveMaxUploadSizeMB,
  validateUploadedFileContent,
  cleanupTempFile,
  ALLOWED_MIME_TYPES,
  ALLOWED_EXTENSIONS,
  MAX_FILE_SIZE,
  DEFAULT_MAX_UPLOAD_SIZE_MB,
};