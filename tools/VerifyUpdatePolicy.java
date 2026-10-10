package dev.syncslop.reporter;

import java.io.File;
import java.io.IOException;
import java.nio.file.Files;

/** Run the production update checks against the downloaded APK and certificates. */
public class VerifyUpdatePolicy {
    interface Check { void run() throws Exception; }

    static void rejects(Check check) throws Exception {
        try { check.run(); } catch (IOException expected) { return; }
        throw new AssertionError("Unsafe update was accepted");
    }

    public static void main(String[] args) throws Exception {
        File apk = new File(args[0]);
        long next = Long.parseLong(args[1]), current = Long.parseLong(args[2]);
        String name = args[3], hash = args[4];
        long size = apk.length();
        UpdatePolicy.validate(name, name, next, current, "/download/phone.apk", hash, size);
        UpdatePolicy.verify(apk, size, hash);
        byte[] oldCert = Files.readAllBytes(new File(args[5]).toPath());
        byte[] newCert = Files.readAllBytes(new File(args[6]).toPath());
        UpdatePolicy.verifySigner(oldCert, newCert);
        rejects(() -> UpdatePolicy.validate("other.package", name, next, current, "/download/phone.apk", hash, size));
        rejects(() -> UpdatePolicy.validate(name, name, current, current, "/download/phone.apk", hash, size));
        rejects(() -> UpdatePolicy.validate(name, name, next, current, "https://other.example/app.apk", hash, size));
        rejects(() -> UpdatePolicy.validate(name, name, next, current, "/download/phone.apk", hash, UpdatePolicy.MAX_BYTES + 1));
        byte[] wrongCert = newCert.clone(); wrongCert[0] ^= 1;
        rejects(() -> UpdatePolicy.verifySigner(oldCert, wrongCert));
        File changed = new File(apk.getParentFile(), "changed.apk");
        byte[] changedBytes = Files.readAllBytes(apk.toPath()); changedBytes[0] ^= 1;
        Files.write(changed.toPath(), changedBytes);
        rejects(() -> UpdatePolicy.verify(changed, size, hash));
        rejects(() -> UpdatePolicy.verify(apk, size + 1, hash));
        System.out.println("Valid update accepted; package, version, path, size, signer and corruption checks passed");
    }
}
