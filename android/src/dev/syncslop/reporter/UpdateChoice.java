package dev.syncslop.reporter;

/** User-selected updater ownership, independent of Android UI and permissions. */
final class UpdateChoice {
    static final String MANUAL = "manual", EXTERNAL = "external", BUILTIN = "builtin";
    static boolean allow(String mode, boolean manual, boolean automatic) {
        return (BUILTIN.equals(mode) && (manual || automatic)) || (MANUAL.equals(mode) && manual);
    }
}
