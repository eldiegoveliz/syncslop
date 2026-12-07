package dev.syncslop.reporter;

import android.content.SharedPreferences;

final class DiagnosticConsent {
 static boolean allowed(SharedPreferences settings){
  String server=settings.getString("server","");
  return !server.isEmpty() && !settings.getString("token","").isEmpty()
      && server.equals(settings.getString("diagnostic_server",null));
 }
}
