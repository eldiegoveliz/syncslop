package dev.syncslop.reporter;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.security.MessageDigest;

/** Platform-independent release checks, also exercised by the host verifier. */
final class UpdatePolicy {
    static final long MAX_BYTES = 10 * 1024 * 1024;

    static void validate(String name, String expectedName, long version, long current,
                         String path, String hash, long bytes) throws IOException {
        if (!expectedName.equals(name) || version <= current ||
            !"/download/phone.apk".equals(path) || hash == null ||
            !hash.matches("[0-9a-f]{64}") || bytes <= 0 || bytes > MAX_BYTES) {
            throw new IOException("Invalid app update description");
        }
    }

    static void verify(File file, long bytes, String expectedHash) throws Exception {
        if (file.length() != bytes || bytes > MAX_BYTES) throw new IOException("Incomplete app update");
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (FileInputStream input = new FileInputStream(file)) {
            byte[] buffer = new byte[8192];
            int count;
            while ((count = input.read(buffer)) != -1) digest.update(buffer, 0, count);
        }
        StringBuilder hash = new StringBuilder();
        for (byte value : digest.digest()) hash.append(String.format("%02x", value & 255));
        if (!hash.toString().equals(expectedHash)) throw new IOException("App update checksum differs");
    }

    static void verifySigner(byte[] installed, byte[] candidate) throws IOException {
        if (installed == null || candidate == null || !MessageDigest.isEqual(installed, candidate))
            throw new IOException("APK signing identity differs");
    }
}
