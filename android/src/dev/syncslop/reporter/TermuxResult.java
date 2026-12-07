package dev.syncslop.reporter;
import android.content.*;
import android.os.Bundle;
import org.json.JSONObject;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class TermuxResult extends BroadcastReceiver {
 private static final String ERRORS="SyntaxError|IndentationError|ImportError|ModuleNotFoundError|PermissionError|FileNotFoundError|JSONDecodeError|ValueError|TypeError|KeyError|OSError|TimeoutError|RuntimeError|Exception";
 static String diagnostic(JSONObject value) {
  if(value==null)return "";
  String stage=value.optString("stage",""),error=value.optString("error","");
  if((!stage.equals("management")&&!stage.equals("resources"))||!error.matches(ERRORS))return "";
  int line=Math.max(0,Math.min(100000,value.optInt("line",0)));
  return "Termux "+stage+" failed ("+error+(line==0?"":" at line "+line)+")";
 }
 static String commandFailure(Bundle value) {
  String status="Termux helper failed (exit "+value.getInt("exitCode",-1);
  int err=value.getInt("err",-1);
  if(err!=-1)status+=", command error "+err;
  String stderr=value.getString("stderr","");
  stderr=stderr.substring(Math.max(0,stderr.length()-4096));
  Matcher error=Pattern.compile("(?m)^("+ERRORS+"):").matcher(stderr);
  String kind="";while(error.find())kind=error.group(1);
  if(!kind.isEmpty()){
   status+=", "+kind;
   Matcher lines=Pattern.compile("(?m)^\\s*File [^\\n]*, line ([0-9]{1,6})(?:,|$)").matcher(stderr);
   int line=0;while(lines.find())line=Integer.parseInt(lines.group(1));
   if(line>0&&line<=100000)status+=" at line "+line;
  }
  // Never persist stderr, errmsg, or parser exception text: they may contain credentials.
  return status+")";
 }
 @Override public void onReceive(Context context,Intent intent){
  Bundle value=intent.getBundleExtra("result");if(value==null)return;
  ReportService.prefs(context).edit().putLong("termux_running_until",0).apply();
  if(!DiagnosticConsent.allowed(ReportService.prefs(context)))return;
  try{
   if(value.getInt("exitCode",-1)!=0||value.getInt("err",-1)!=-1){
    ReportService.prefs(context).edit().putString("termux_status",commandFailure(value)).apply();return;
   }
   String stdout=value.getString("stdout","");
   if(stdout.length()>256*1024){ReportService.prefs(context).edit().putString("termux_status","Termux helper report is too large").apply();return;}
   JSONObject report=new JSONObject(stdout);
   String failure=diagnostic(report.optJSONObject("termux_diagnostic"));
   if(report.has("processes")){
    if(report.getJSONArray("processes").length()>24){ReportService.prefs(context).edit().putString("termux_status","Too many Termux processes").apply();return;}
    ReportService.prefs(context).edit().putString("termux_report",report.toString()).putLong("termux_at",System.currentTimeMillis())
     .putString("termux_status",failure.isEmpty()?"Termux connected":"Termux processes connected; "+failure).apply();
   }else ReportService.prefs(context).edit().putString("termux_status",failure.isEmpty()?"Termux helper returned no process report":failure).apply();
   if(report.has("management"))ReportService.prefs(context).edit().putString("management_report",report.getJSONObject("management").toString()).putLong("management_at",System.currentTimeMillis()).apply();
  }catch(Exception e){ReportService.prefs(context).edit().putString("termux_status","Termux helper returned an invalid report").apply();}
 }
}
