package dev.syncslop.reporter;

public class VerifyUpdateChoice {
    public static void main(String[] args) {
        for (String mode : new String[]{"manual", "external", "builtin", "unknown"}) {
            for (boolean manual : new boolean[]{false, true}) {
                for (boolean automatic : new boolean[]{false, true}) {
                    boolean expected = mode.equals("builtin") ? manual || automatic : mode.equals("manual") && manual;
                    if (UpdateChoice.allow(mode, manual, automatic) != expected)
                        throw new AssertionError("Wrong update owner or consent: " + mode);
                }
            }
        }
        System.out.println("Updater ownership and manual/automatic consent matrix passed");
    }
}
