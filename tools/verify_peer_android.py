#!/usr/bin/env python3
"""Verify the real standalone-peer Android intent, callback, bootstrap and APK.

Only Android IPC and the Java activity boundary are substituted. Production
Java classes, Android JSON, RSA signatures and the installed Python peer run.
Every device path, signing key and process belongs to a temporary fixture.
This is not a physical Android permission or screen-off execution test.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


def run(command, *, timeout=120, **kwargs):
    result = subprocess.run([str(value) for value in command], capture_output=True,
                            text=True, timeout=timeout, **kwargs)
    if result.returncode:
        # Generated source and response values can include transient tickets.
        raise RuntimeError('Verification subprocess failed: %s (exit %d)' %
                           (Path(str(command[0])).name, result.returncode))
    return result.stdout


HARNESS = r'''package dev.syncslop.reporter;
import android.app.*;import android.content.*;import android.os.*;
import java.io.*;import java.net.*;import java.nio.charset.StandardCharsets;
import java.lang.ref.WeakReference;import java.nio.file.*;import org.json.*;
public final class VerifyPeerTermux {
 static void require(boolean value,String name){if(!value)throw new AssertionError(name);}
 static Context context(String assets){Context c=new Context();c.assets=Paths.get(assets);
  c.values.put("enabled",true);c.values.put("termux",true);c.values.put("token","LEGACY_SECRET_FIXTURE");
  c.values.put("server","https://legacy.invalid/");return c;}
 static void legacy(Context c){require(Boolean.TRUE.equals(c.values.get("enabled")),"report preference");
  require(Boolean.TRUE.equals(c.values.get("termux")),"worker preference");require(c.stopped==0,"report service stopped");}
 static String[] handoff(Context c,String action)throws Exception{
  require(c.started!=null&&"com.termux.RUN_COMMAND".equals(c.started.action),"intent");
  require("com.termux".equals(c.started.packageName)&&"com.termux.app.RunCommandService".equals(c.started.className),"recipient");
  require(Boolean.TRUE.equals(c.started.extras.get("com.termux.RUN_COMMAND_BACKGROUND")),"background");
  PendingIntent p=(PendingIntent)c.started.extras.get("com.termux.RUN_COMMAND_PENDING_INTENT");
  require(p!=null&&action.equals(p.intent.getStringExtra("peer_action")),"typed callback");
  require(p.flags==(PendingIntent.FLAG_MUTABLE|PendingIntent.FLAG_ONE_SHOT),"callback flags");
  require((Long)c.values.get("peer_elapsed_until")>android.os.SystemClock.elapsedRealtime(),"inflight guard");
  return (String[])c.started.extras.get("com.termux.RUN_COMMAND_ARGUMENTS");}
 static void syntheticCallback(Context c,String action,String stdout){
   // Isolate result projection from transport in tests that do not dispatch a command.
   c.values.put("peer_active_action",action);c.values.put("peer_attempt","fixture");
   c.values.put("peer_elapsed_until",android.os.SystemClock.elapsedRealtime()+30000);
   callback(c,action,stdout);
 }
 static void callback(Context c,String action,String stdout){Bundle b=new Bundle();b.putInt("exitCode",0);b.putInt("err",-1);b.putString("stdout",stdout);
  new PeerTermuxResult().onReceive(c,new Intent("result").putExtra("peer_action",action)
   .putExtra("peer_attempt",(String)c.values.get("peer_attempt")).putExtra("result",b));}
 public static void main(String[] args)throws Exception{
  Context c=context(args[1]);
  if(args[0].equals("handoff")||args[0].equals("execute")){
   String action=args[2];if(args.length>6)c.values.put("peer_data_root",args[6]);
   PeerTermuxAccess.send(c,action);String[] command=handoff(c,action);
   if(action.equals("prepare")){
    require("/data/data/com.termux/files/usr/bin/sh".equals(c.started.extras.get("com.termux.RUN_COMMAND_PATH")),"fixed shell");
    require(command.length==2&&command[0].equals("-c")&&command[1].equals(PeerTermuxAccess.PREPARE),"fixed packages");
    require(!c.started.extras.containsKey("com.termux.RUN_COMMAND_STDIN"),"no user script");
    if(args.length>3)Files.write(Paths.get(args[3]),command[1].getBytes("UTF-8"));
   }else{
    require("/data/data/com.termux/files/usr/bin/python".equals(c.started.extras.get("com.termux.RUN_COMMAND_PATH")),"fixed python");
    require(command.length==3&&command[0].equals("-B")&&command[1].equals("-c")&&command[2].equals(PeerTermuxAccess.PROGRAM),"fixed loader");
    String stdin=(String)c.started.extras.get("com.termux.RUN_COMMAND_STDIN");JSONObject payload=new JSONObject(stdin);
    if(action.equals("bootstrap")){
     require(stdin.length()<256&&payload.has("transfer"),"small bootstrap intent");
    }else require(payload.getJSONObject("request").getString("action").equals(action),"action payload");
    require(!stdin.contains("LEGACY_SECRET_FIXTURE")&&!stdin.contains("legacy.invalid"),"legacy credentials");
    require(!command[2].contains("LEGACY_SECRET_FIXTURE"),"argument credential");
    Intent original=c.started;PeerTermuxAccess.send(c,action);require(c.started==original,"duplicate inflight");
    ProcessBuilder process=new ProcessBuilder(args[4],"-B","-c",command[2]);
    process.environment().put("HOME",args[5]);
    process.redirectOutput(Paths.get(args[3]).toFile()).redirectError(ProcessBuilder.Redirect.INHERIT);
    java.lang.Process termux=process.start();
    try(OutputStream input=termux.getOutputStream()){input.write((stdin+"\n").getBytes(StandardCharsets.UTF_8));}
    require(termux.waitFor()==0,"real Termux Python command");
   }
   legacy(c);
  }else{
   PeerTermuxAccess.send(c,"start");
   c.values.put("peer_elapsed_until",android.os.SystemClock.elapsedRealtime()+86400000);
   require(!PeerTermuxAccess.busy(ReportService.prefs(c)),"previous boot cannot block recovery");
   PeerTermuxAccess.send(c,"start");
   android.provider.Settings.Global.boot++;
   PeerTermuxAccess.checkBoot(c);
   require(!PeerTermuxAccess.busy(ReportService.prefs(c)),"reboot invalidates even an in-range deadline");
   PeerTermuxAccess.send(c,"start");
   Intent deniedStart=((PendingIntent)c.started.extras.get("com.termux.RUN_COMMAND_PENDING_INTENT")).intent;
   Bundle deniedResult=new Bundle();deniedResult.putInt("err",1);
   new PeerTermuxResult().onReceive(c,deniedStart.putExtra("result",deniedResult));
   require(c.values.containsKey("peer_start_error")&&Boolean.TRUE.equals(c.values.get("peer_overview_failed"))&&Boolean.TRUE.equals(c.values.get("peer_access_recheck"))
    &&c.values.get("peer_status").toString().contains("Repair Termux access"),"failed start retains access guidance");
   PeerTermuxAccess.send(c,"status");
   Intent missing=((PendingIntent)c.started.extras.get("com.termux.RUN_COMMAND_PENDING_INTENT")).intent;
   PeerTermuxAccess.cancelStatus(ReportService.prefs(c));
   PeerTermuxAccess.send(c,"start");handoff(c,"start");
   new PeerTermuxResult().onReceive(c,missing.putExtra("result",new Bundle()));
   require("start".equals(c.values.get("peer_active_action")),"lost status cannot overwrite start");
   callback(c,"start","{\"action\":\"start\",\"peer_result\":{\"running\":true}}");
   PeerTermuxAccess.send(c,"native","retry","fixture",new JSONObject());
   c.values.put("peer_elapsed_until",1L);PeerTermuxAccess.expire(ReportService.prefs(c));
   require("{}".equals(c.values.remove("peer_native_receipt"))&&Boolean.TRUE.equals(c.values.get("peer_overview_failed")),"native timeout reaches Home recovery");
   PeerTermuxAccess.send(c,"status");
   PeerTermuxAccess.send(c,"prepare");handoff(c,"prepare");
   Intent first=c.started;
   PeerTermuxAccess.send(c,"prepare");require(first==c.started,"no duplicate install");
   Intent late=((PendingIntent)first.extras.get("com.termux.RUN_COMMAND_PENDING_INTENT")).intent;
   c.values.put("peer_elapsed_until",1L);PeerTermuxAccess.expire(ReportService.prefs(c));
   require(c.values.get("peer_status").toString().contains("timed out"),"lost callback recovery");
   PeerTermuxAccess.send(c,"prepare");Intent retry=c.started;
   Bundle success=new Bundle();success.putInt("exitCode",0);
   new PeerTermuxResult().onReceive(c,late.putExtra("result",success));
   require(c.started==retry&&"prepare".equals(c.values.get("peer_active_action")),"late result ignored");
   callback(c,"prepare","");handoff(c,"bootstrap");legacy(c);
   callback(c,"bootstrap","{\"action\":\"bootstrap\",\"peer_result\":{\"running\":true}}");
   require(Boolean.TRUE.equals(c.values.get("peer_enabled")),"enabled standalone");legacy(c);
   require(c.values.get("peer_status").toString().contains("Return"),"background return instruction");
   MainActivity owner=new MainActivity();
   PeerTermuxResult.foreground=new WeakReference<>(owner);
   String url="http://127.0.0.1:5432/#ticket="+new String(new char[64]).replace((char)0,'a');
   JSONObject open=new JSONObject().put("action","open").put("peer_result",new JSONObject().put("action","open_local_page").put("url",url));
   syntheticCallback(c,"open",open.toString());require(url.equals(owner.opened),"review link opened on phone");
   require(!c.values.toString().contains("#ticket="),"review ticket not stored");
   owner.opened=null;open.getJSONObject("peer_result").put("url",url.replace("127.0.0.1","example.com"));
   syntheticCallback(c,"open",open.toString());require(owner.opened==null,"remote review link rejected");
   PeerTermuxResult.foreground.clear();
   String jobID=new String(new char[32]).replace('\0','a');
   PeerTermuxAccess.send(c,"native","retry",jobID,new JSONObject());handoff(c,"native");
   JSONObject nativePayload=new JSONObject((String)c.started.extras.get("com.termux.RUN_COMMAND_STDIN"));
   require(nativePayload.getJSONObject("request").getString("request_id").equals(jobID),"native durable request");
   callback(c,"native",new JSONObject().put("action","native").put("peer_result",new JSONObject().put("state","pending")).toString());
   require(new JSONObject(c.values.get("peer_native_receipt").toString()).getString("state").equals("pending"),"native receipt survives background");legacy(c);
   syntheticCallback(c,"bootstrap","{\"peer_error\":\"PermissionError\",\"peer_reason\":\"storage_permission\"}");
   require(c.values.get("peer_status").toString().contains("storage permission"),"permission guidance");legacy(c);
   syntheticCallback(c,"bootstrap",new JSONObject().put("peer_error","InstallError").put("peer_reason","setup")
    .put("peer_error_file","peer_installer.py").put("peer_error_line",343).put("message","SECRET_DIAGNOSTIC_FIXTURE").toString());
   require(c.values.get("peer_status").toString().contains("InstallError at peer_installer.py:343"),"safe setup diagnostic");
   syntheticCallback(c,"bootstrap",new JSONObject().put("peer_error","InstallError").put("peer_runtime_error","RuntimeError")
    .put("peer_runtime_file","peer_app.py").put("peer_runtime_line",185).toString());
   require(c.values.get("peer_status").toString().contains("RuntimeError at peer_app.py:185"),"child runtime diagnostic");
   syntheticCallback(c,"bootstrap",new JSONObject().put("peer_error","ValueError").put("peer_error_file","SECRET_DIAGNOSTIC_FIXTURE")
    .put("peer_error_line",-1).put("message","SECRET_DIAGNOSTIC_FIXTURE").toString());
   require(!new JSONObject(c.values).toString().contains("SECRET_DIAGNOSTIC_FIXTURE"),"diagnostic message and path redacted");legacy(c);
   String versionReport="{\"action\":\"bundle_status\",\"peer_result\":{\"current_version\":13,\"bundled_version\":14,\"update_available\":true}}";
   Intent beforeCheck=c.started;syntheticCallback(c,"bundle_status",versionReport);
   require(c.started==beforeCheck,"manual engine check never updates");
   require(c.values.get("peer_status").toString().contains("13")&&c.values.get("peer_status").toString().contains("14"),"installed/bundled comparison");
   c.values.put("peer_auto_update",true);syntheticCallback(c,"bundle_status",versionReport);handoff(c,"bundle_update");
   String updateStdin=(String)c.started.extras.get("com.termux.RUN_COMMAND_STDIN");
   require(updateStdin.length()<256,"small bundled update intent");
   JSONObject transfer=new JSONObject(updateStdin).getJSONObject("transfer");
   try(Socket denied=new Socket("127.0.0.1",transfer.getInt("port"))){
    denied.setSoTimeout(2000);
    denied.getOutputStream().write(new byte[36]);
    require(denied.getInputStream().read()==-1,"incorrect token denied");
   }
   JSONObject updatePayload;
   try(Socket connection=new Socket("127.0.0.1",transfer.getInt("port"))){
    connection.setSoTimeout(2000);
    connection.getOutputStream().write(transfer.getString("token").getBytes(StandardCharsets.US_ASCII));
    byte[] body=new byte[transfer.getInt("size")];
    DataInputStream input=new DataInputStream(connection.getInputStream());
    input.readFully(body);
    require(input.read()==-1,"only one payload transferred");
    updatePayload=new JSONObject(new String(body,StandardCharsets.UTF_8));
   }
   require(updatePayload.has("bundle")&&updatePayload.has("metadata"),"actual signed bundled update assets");
   require(c.values.get("peer_update_request").equals(updatePayload.getJSONObject("request").getString("request_id")),"retry ID saved before Termux handoff");
   syntheticCallback(c,"resume_update","{\"action\":\"resume_update\",\"peer_result\":{\"phase\":\"complete\"}}");
   require(!c.values.containsKey("peer_update_request"),"completed retry cleared");
   c.values.put("peer_auto_update",false);
   android.provider.Settings.Global.boot++;
   c.values.put("peer_elapsed_until",android.os.SystemClock.elapsedRealtime()+120000);new BootReceiver().onReceive(c,new Intent(Intent.ACTION_BOOT_COMPLETED));
   handoff(c,"start");require(c.foregroundStarts==1,"legacy boot preserved");legacy(c);
   c.values.put("peer_overview_failed",true);callback(c,"start","{\"action\":\"start\",\"peer_error\":\"OSError\"}");
   require(SyncNotice.shown==1,"failed start after a restart is announced");
   PeerTermuxAccess.send(c,"start");
   callback(c,"start","{\"action\":\"start\",\"peer_result\":{\"running\":true}}");
   require(SyncNotice.shown==0,"a later start withdraws the notice");
   require(PeerTermuxAccess.KEEPER.equals(((String[])c.started.extras.get("com.termux.RUN_COMMAND_ARGUMENTS"))[2]),"a started engine keeps Termux active");
   PeerTermuxAccess.send(c,"prepare");
   Intent repair=c.started;
   new BootReceiver().onReceive(c,new Intent(Intent.ACTION_BOOT_COMPLETED));
   require(c.started==repair&&"prepare".equals(c.values.get("peer_active_action")),"late boot preserves current repair");
   Bundle interrupted=new Bundle();interrupted.putInt("exitCode",76);
   new PeerTermuxResult().onReceive(c,((PendingIntent)repair.extras.get("com.termux.RUN_COMMAND_PENDING_INTENT")).intent.putExtra("result",interrupted));
   require(c.values.get("peer_start_error").toString().contains("interrupted")&&Boolean.TRUE.equals(c.values.get("peer_access_recheck")),"installed repair guidance");
   c.started=null;c.values.put("termux_running_until",0L);TermuxAccess.collect(c);
   require(c.started==null,"legacy upgrade defaults to private reports off");
   c.values.put("diagnostic_server",c.values.get("server"));TermuxAccess.collect(c);
   require(c.started!=null && c.started.extras.containsKey("com.termux.RUN_COMMAND_ARGUMENTS"),"opt-in legacy collection preserved");
   Context unsupported=context(args[1]);unsupported.version="0.108";
   try{PeerTermuxAccess.send(unsupported,"bootstrap");throw new AssertionError("unsupported version");}catch(java.io.IOException expected){}
   Context denied=context(args[1]);denied.permission=1;
   try{PeerTermuxAccess.send(denied,"bootstrap");throw new AssertionError("permission denied");}catch(java.io.IOException expected){}
   for(String bad:new String[]{"shell","bootstrap;id","update https://external.invalid"}){
    try{PeerTermuxAccess.send(context(args[1]),bad);throw new AssertionError("arbitrary command");}catch(java.io.IOException expected){}
   }
  }
  System.out.println("{\"passed\":true}");
 }
}'''


def stubs(old):
    values = {name: value for name, value in old.STUBS.items()
              if not name.endswith('VerifyTermux.java')}
    values['android/provider/Settings.java'] = '''package android.provider;
public class Settings {public static class Global {
 public static int boot=1; public static final String BOOT_COUNT="boot_count";
 public static int getInt(Object resolver,String key,int fallback){return boot;}
}}'''
    values['android/os/SystemClock.java'] = '''package android.os;
public class SystemClock {public static long elapsedRealtime(){return System.nanoTime()/1000000;}}'''
    values['android/content/SharedPreferences.java'] = '''package android.content;
public interface SharedPreferences {
 long getLong(String key,long fallback);String getString(String key,String fallback);
 boolean getBoolean(String key,boolean fallback);boolean contains(String key);Editor edit();
 interface Editor {Editor putLong(String key,long value);Editor putString(String key,String value);
 Editor putBoolean(String key,boolean value);Editor remove(String key);boolean commit();void apply();}
}'''
    values['android/content/Context.java'] = '''package android.content;
import java.nio.file.*;import java.util.*;import android.content.res.*;import android.content.pm.*;
public class Context {
 public Object getContentResolver(){return null;}
 public final Map<String,Object> values=new HashMap<>();public Intent started;public Path assets;
 public int stopped=0,foregroundStarts=0,permission=0;public String version="0.118.0";
 private final SharedPreferences prefs=new SharedPreferences(){
 public long getLong(String k,long f){return values.containsKey(k)?(Long)values.get(k):f;}
 public String getString(String k,String f){return values.containsKey(k)?(String)values.get(k):f;}
 public boolean getBoolean(String k,boolean f){return values.containsKey(k)?(Boolean)values.get(k):f;}
 public boolean contains(String k){return values.containsKey(k);}
 public Editor edit(){return new Editor(){public Editor putLong(String k,long v){values.put(k,v);return this;}
 public Editor putString(String k,String v){values.put(k,v);return this;}
 public Editor putBoolean(String k,boolean v){values.put(k,v);return this;}
 public Editor remove(String k){values.remove(k);return this;}public boolean commit(){return true;}public void apply(){}};}};
 public SharedPreferences getSharedPreferences(String n,int m){return prefs;}
 public AssetManager getAssets(){return new AssetManager(assets);}
 public int checkSelfPermission(String p){return permission;}
 public PackageManager getPackageManager(){return new PackageManager(version);}
 // Android refuses this for an app in the background, which Termux is after a restart.
 public ComponentName startService(Intent i){throw new IllegalStateException("app is in background");}
 public ComponentName startForegroundService(Intent i){
  if("com.termux.RUN_COMMAND".equals(i.action))started=i;else foregroundStarts++;return new ComponentName("com.termux","service");}
 public boolean stopService(Intent i){stopped++;return true;}
}'''
    values['android/content/pm/PackageManager.java'] = '''package android.content.pm;
public class PackageManager {public static final int PERMISSION_GRANTED=0;private final String version;
 public PackageManager(String v){version=v;}public PackageInfo getPackageInfo(String p,int f){return new PackageInfo(version);}}
'''
    values['android/content/pm/PackageInfo.java'] = '''package android.content.pm;
public class PackageInfo {public String versionName;public PackageInfo(String v){versionName=v;}}'''
    values['android/content/Intent.java'] = values['android/content/Intent.java'].replace(
        'public class Intent {', 'public class Intent {\n public static final String ACTION_BOOT_COMPLETED="boot",ACTION_MY_PACKAGE_REPLACED="replaced";').replace(
        'public Bundle getBundleExtra', 'public String getAction(){return action;}\n public String getStringExtra(String key){return (String)extras.get(key);}\n public Bundle getBundleExtra')
    values['android/app/PendingIntent.java'] = '''package android.app;
import android.content.*;import android.os.*;
public class PendingIntent implements Parcelable {
 public static final int FLAG_ONE_SHOT=1073741824,FLAG_UPDATE_CURRENT=134217728,FLAG_MUTABLE=33554432;
 public Intent intent;public int flags;
 public static PendingIntent getBroadcast(Context c,int code,Intent i,int f){PendingIntent p=new PendingIntent();p.intent=i;p.flags=f;return p;}
 public int describeContents(){return 0;}public void writeToParcel(Parcel p,int f){}
}'''
    values['dev/syncslop/reporter/WorkerTermuxInstall.java'] = '''package dev.syncslop.reporter;
final class WorkerTermuxInstall {
 static void rebooted(android.content.Context context){}
 static void maybe(android.content.Context context,boolean force){}
}'''
    values['dev/syncslop/reporter/SyncNotice.java'] = '''package dev.syncslop.reporter;
final class SyncNotice {static int shown=0;
 static void show(android.content.Context context){shown++;}
 static void clear(android.content.Context context){shown=0;}
}'''
    values['dev/syncslop/reporter/MainActivity.java'] = '''package dev.syncslop.reporter;
final class MainActivity {public String opened;public void runOnUiThread(Runnable r){r.run();}
 public void openPeerPage(String url){opened=url;}}'''
    values['dev/syncslop/reporter/VerifyPeerTermux.java'] = HARNESS
    return values


def keypair(root):
    private, public = root / 'signing.pem', root / 'public.json'
    run(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', private])
    private.chmod(0o600)
    pem = root / 'public.pem'
    run(['openssl', 'pkey', '-in', private, '-pubout', '-out', pem])
    text = run(['openssl', 'pkey', '-pubin', '-in', pem, '-text', '-noout'])
    modulus = re.search(r'Modulus:\s*(.*?)Exponent:', text, re.S)[1]
    public.write_text(json.dumps({'n': re.sub('[^0-9a-fA-F]', '', modulus).lstrip('0'), 'e': 65537}))
    return private, public


def verify(args, root):
    old = module('termux_boundary_fixture', args.source / 'tools/verify_termux_helper.py')
    installer = module('android_installer_under_test', args.source / 'peer_installer.py')
    if not args.json_jar.exists():
        data = urllib.request.urlopen(old.JSON_URL, timeout=30).read(128 * 1024)
        if hashlib.sha256(data).hexdigest() != old.JSON_SHA256:
            raise AssertionError('Android JSON dependency digest differs')
        args.json_jar.parent.mkdir(parents=True, exist_ok=True)
        args.json_jar.write_bytes(data)
    assert hashlib.sha256(args.json_jar.read_bytes()).hexdigest() == old.JSON_SHA256
    source = root / 'source'
    source.mkdir()
    shutil.copytree(args.source / 'android', source / 'android')
    (source / 'tools').mkdir()
    shutil.copy2(args.source / 'tools/build_reporter_apk.py', source / 'tools/build_reporter_apk.py')
    for name in installer.ALLOWED - {'peer_release_key.json'}:
        path = (args.platform_source if name == 'peer_platform.py' and args.platform_source else args.source) / name
        if path.is_file():
            shutil.copy2(path, source / name)
        elif name in installer.REQUIRED:
            raise AssertionError('Missing actual portable source: ' + name)
    for name in ('device_manager.py', 'resource_report.py'):
        shutil.copy2(args.source / name, source / name)
    (source / 'worker').mkdir()
    shutil.copy2(args.source / 'worker/device_manager.py', source / 'worker/device_manager.py')
    if args.patch:
        run(['git', 'apply', '--include=android/*', '--include=tools/build_reporter_apk.py', args.patch], cwd=source)
    private, public = keypair(root)
    built = installer.build_bundle(source, root / 'peer.zip', private, public, version=1)
    bundle, metadata = Path(built['bundle_path']), Path(built['metadata_path'])
    assets = root / 'assets'
    assets.mkdir()
    for src, name in ((source / 'peer_installer.py', 'peer_installer.py'), (bundle, 'peer_bundle.zip'),
                      (metadata, 'peer_bundle.json'), (public, 'peer_release_key.json'),
                      (public, 'release_key.json'), (source / 'device_manager.py', 'device_manager.py'),
                      (source / 'resource_report.py', 'resource_report.py')):
        shutil.copy2(src, assets / name)
    stubroot, classes = root / 'stubs', root / 'classes'
    for name, contents in stubs(old).items():
        target = stubroot / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents)
    classes.mkdir()
    android = args.sdk / 'platforms/android-35/android.jar'
    java = source / 'android/src/dev/syncslop/reporter'
    run(['javac', '-encoding', 'UTF-8', '--release', '8', '-cp', str(args.json_jar) + os.pathsep + str(android),
         '-d', classes, *sorted(stubroot.rglob('*.java')),
         *(java / name for name in ('PeerTermuxAccess.java', 'PeerTermuxResult.java', 'TermuxAccess.java',
                                    'TermuxResult.java', 'DiagnosticConsent.java', 'BootReceiver.java'))])
    def invoke(mode, *values):
        return json.loads(run(['java', '-Xmx128m', '-cp', os.pathsep.join(map(str, (classes, args.json_jar, android))),
                              'dev.syncslop.reporter.VerifyPeerTermux', mode, assets, *values]))
    invoke('contract')
    prepare_file = root / 'prepare.sh'
    invoke('handoff', 'prepare', prepare_file)
    # Substitute the Android executable prefix only. Execute the real Java
    # preparation command against a package fixture with Termux's library/tool
    # split, rather than merely asserting the generated command text.
    prefix = root / 'termux-bin'
    prefix.mkdir()
    (prefix / 'python').symlink_to(sys.executable)
    openssl = shutil.which('openssl')
    assert openssl, 'Verification needs the real OpenSSL executable'
    calls = prefix / 'pkg-calls.json'
    pkg = prefix / 'pkg'
    pkg.write_text('#!' + sys.executable + '\n' +
        'import json,os,sys\nfrom pathlib import Path\n' +
        'root=Path(__file__).parent\n' +
        '(root/"pkg-calls.json").write_text(json.dumps(sys.argv[1:]))\n' +
        'mode=os.environ.get("SYNCSLOP_PREPARE_FIXTURE", "install")\n' +
        'assert os.environ["DEBIAN_FRONTEND"]=="noninteractive" and not sys.stdin.read()\n' +
        'assert Path(os.environ["APT_CONFIG"]).read_text().strip()==\'Dpkg::Options:: "--force-confold";\'\n' +
        'if mode=="hang":import time;time.sleep(60)\n' +
        'if mode=="fail":sys.exit(28)\n' +
        'if mode=="install" and "openssl-tool" in sys.argv[1:]:\n' +
        ' (root/"openssl").symlink_to(' + repr(openssl) + ')\n')
    pkg.chmod(0o700)
    prepared = prepare_file.read_text().replace('/data/data/com.termux/files/usr/bin', str(prefix))
    def prepare(mode):
        return subprocess.run(['sh', '-c', prepared.replace('timeout -k 15 600', 'timeout -k 1 1') if mode == 'hang' else prepared], capture_output=True,
                              env={**os.environ, 'HOME': str(root), 'SYNCSLOP_PREPARE_FIXTURE': mode}, timeout=20)
    import fcntl
    with (root / '.syncslop-prepare.lock').open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        assert prepare('install').returncode == 75 and not calls.exists()
    journal = root / 'var/lib/dpkg/updates/0000'
    journal.parent.mkdir(parents=True)
    journal.touch()
    assert prepare('install').returncode == 76 and not calls.exists()
    journal.unlink()
    assert prepare('hang').returncode == 124, 'Unresponsive package command must time out'
    assert prepare('claim-success').returncode != 0, 'Missing executable cannot report preparation success'
    assert prepare('fail').returncode == 28, 'Package failure must reach the Android callback'
    assert prepare('install').returncode == 0
    assert json.loads(calls.read_text()) == ['install', '-y', 'python', 'openssl-tool']
    calls.unlink()
    assert prepare('fail').returncode == 0 and not calls.exists(), 'Ready device must avoid package/network work'
    (prefix / 'python').unlink()
    (prefix / 'python').write_text('#!/bin/sh\nexit 41\n')
    (prefix / 'python').chmod(0o700)
    assert prepare('claim-success').returncode == 41 and calls.exists(), 'Broken Python runtime must fail before bootstrap'
    (prefix / 'python').unlink()
    (prefix / 'python').symlink_to(sys.executable)
    (prefix / 'openssl').unlink()
    calls.unlink()
    (prefix / 'openssl').write_text('#!/bin/sh\nexit 42\n')
    (prefix / 'openssl').chmod(0o700)
    assert prepare('claim-success').returncode == 42 and calls.exists(), 'Broken OpenSSL tool must fail before bootstrap'
    (prefix / 'openssl').unlink()
    (prefix / 'openssl').symlink_to(openssl)
    response = root / 'termux-response.json'
    home = root / 'device-home'
    home.mkdir()
    legacy = home / '.local/state/legacy-fixture.json'
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"enabled":true,"held_plan":"fixture-held"}')
    before = legacy.read_bytes()
    # Run the exact Java-produced command in a subprocess with an isolated
    # home while the Java process serves the payload over loopback.
    def execute(action, device_home=home, *options):
        invoke('execute', action, response, sys.executable, device_home, *options)
        return json.loads(response.read_text())
    state = installer.InstallConfig(home=home, platform='termux').state_dir
    summary = {'production_java_intent_and_callback': True, 'typed_actions_and_permission_boundary': True,
               'background_callback_requires_return': True, 'legacy_preferences_boot_and_collection_preserved': True,
               'transient_ticket_not_persisted': True, 'physical_android_permission_and_screenoff': False}
    summary.update(termux_openssl_tool_prepared=True, missing_executable_and_package_failure_rejected=True,
                   prepared_device_avoids_package_network=True, dependency_runtimes_checked=True, safe_setup_diagnostic=True)
    try:
        report = execute('bootstrap')
        assert report.get('peer_result', {}).get('running') is True, report.get('peer_error')
        config = json.loads((state / 'device.json').read_text())
        assert Path(config['syncslop_root']) == home / 'Syncslop-peer'
        assert legacy.read_bytes() == before
        data = b'Android typed bootstrap real watcher fixture\n'
        (Path(config['collections'][0]['root']) / 'fixture.txt').write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        stored = home / 'Syncslop-peer/bridge/objects' / digest[:2] / digest
        deadline = time.monotonic() + 25
        while not stored.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert stored.read_bytes() == data
        overview = execute('status')['peer_result']
        assert overview['title'] == 'Connect another device', overview
        for old_peer, expected in [({}, 'Saved'), ({'received': 1}, 'Paired'), ({'confirmed': True}, 'Paired')]:
            old_overview = installer.android_overview({'running': True, 'peers': {'desktop': old_peer}})
            assert old_overview['devices'][0]['state'] == expected and old_overview['title'] == 'Saved devices'
        for peer in ({'confirmed': False}, {'confirmed': True, 'error': 'offline'}):
            waiting = installer.android_overview({'running': True, 'peers': {'desktop': peer}})
            assert waiting['title'] == 'Waiting for a device' and waiting['devices'][0]['state'] != 'Paired'
        assert set(overview) == {'title', 'detail', 'tone', 'folder_count', 'device_count', 'folders', 'devices',
                                 'can_add_folder', 'needs_network', 'engine_version', 'activity'}
        assert overview['folder_count'] == 1 and overview['device_count'] == 0
        assert overview['folders'][0]['name'] == config['collections'][0]['id']
        folder = overview['folders'][0]
        assert folder['location'] == 'Termux / Syncslop-peer/files', folder
        assert set(folder) - {'scan_path', 'location'} == {'name', 'state', 'tone', 'mode', 'scanned', 'changed', 'phase', 'targets'}
        if 'scan_path' in folder:
            assert folder['scan_path'] == 'fixture.txt'
        assert overview['engine_version'] == 1
        assert str(home) not in json.dumps(overview)
        selected = home / 'Phone photos'
        selected.mkdir()
        cmd = {'action': 'native', 'operation': 'folder', 'request_id': 'a' * 32,
               'args': {'id': 'photos', 'root': str(selected), 'mode': 'sync', 'archive_targets': []}}
        outcome = installer.android_action(cmd, home=home, trusted_public_key=public)
        assert outcome == {'state': 'done'}, outcome
        folders = installer._read(state / 'device.json')['collections']
        assert [folder['id'] for folder in folders] == ['files', 'photos']
        assert folders[0]['root'] == config['collections'][0]['root']
        result = installer.android_action({'action': 'native', 'operation': 'retry', 'request_id': 'b' * 32},
                                          home=home, trusted_public_key=public)
        assert result == {'state': 'done', 'engine_ready': True}
        assert installer.android_action({**cmd, 'operation': 'poll'}, home=home, trusted_public_key=public) == outcome
        for operation, paused in (('pause', True), ('resume', False)):
            outcome = installer.android_action({'action': 'native', 'operation': operation,
                'request_id': 'c' * 32 if paused else 'd' * 32, 'args': {'collection': 'photos'}},
                home=home, trusted_public_key=public)
            assert outcome == {'state': 'done'}
            local = installer.control(state, 'status')
            assert local['paused']['photos'] == paused and not local['paused']['files']
        summary['native_add_and_retry_without_browser'] = True
        opened = execute('open')['peer_result']
        assert opened['action'] == 'open_local_page'
        assert re.fullmatch(r'http://127\.0\.0\.1:\d{1,5}/?#ticket=[0-9a-f]{64}', opened['url'])
        assert execute('stop')['peer_result']['running'] is False
        assert execute('status')['peer_result']['title'] == 'Sync is stopped'
        manifest = installer._manifest(state)
        manifest.pop('startup')
        installer._json(state / 'installation.json', manifest)
        script = next((home / '.termux/boot').glob('syncslop-peer-*.sh'))
        original_script = script.read_bytes()
        script.write_bytes(b'local changes')
        partial = installer.android_action({'action': 'bootstrap'}, home=home, trusted_public_key=public)
        assert partial['running'] and partial['startup_pending'] and script.read_bytes() == b'local changes'
        script.write_bytes(original_script)
        # A repair must start the trusted engine without reading the new APK bundle.
        repaired = installer.android_action({'action': 'bootstrap'}, home=home, trusted_public_key=public,
                                             bundle_path=root / 'missing.zip', metadata_path=root / 'missing.json')
        assert repaired['running'] is True and installer._manifest(state)['startup']['kind'] == 'termux-boot'
        installer._json(state / 'activation.json', {'previous': None, 'candidate': manifest['active']['id']})
        assert execute('bootstrap')['peer_result']['running'] is True
        assert not (state / 'activation.json').exists()
        summary['android_overview_excludes_private_paths'] = True
        occupied = root / 'occupied-folder'
        occupied.mkdir()
        (occupied / 'preserved.txt').write_text('Do not initial-merge this folder')
        other_home = root / 'another-device-home'
        other_home.mkdir()
        diagnostic = execute('bootstrap', other_home, occupied)
        assert diagnostic['peer_reason'] == 'empty_folder'
        assert diagnostic['peer_error'] == 'InstallError'
        assert diagnostic['peer_error_file'] == 'peer_installer.py'
        assert 0 < diagnostic['peer_error_line'] <= 100000
        assert str(occupied) not in json.dumps(diagnostic)
        assert (occupied / 'preserved.txt').read_text() == 'Do not initial-merge this folder'
        assert legacy.read_bytes() == before
        summary.update(real_rsa_signed_bootstrap=True, installed_watcher_captures_bytes=True,
                       typed_open_and_stop=True, populated_folder_refused=True, legacy_state_bytes_preserved=True)
    finally:
        if (state / 'installation.json').exists():
            installer.control(state, 'stop')
    # A signed runtime fails during real background startup. The secret-bearing
    # exception message stays in neither the loader response nor app diagnostics.
    broken_source = root / 'broken-source'
    shutil.copytree(source, broken_source)
    runtime = broken_source / 'peer_app.py'
    original = runtime.read_text()
    needle = "    if args.action == 'run':\n"
    assert original.count(needle) == 1
    runtime.write_text(original.replace(needle, needle +
        "        raise RuntimeError('SECRET_CHILD_EXCEPTION_FIXTURE')\n"))
    broken = installer.build_bundle(broken_source, root / 'broken-peer.zip', private, public, version=1)
    shutil.copy2(broken['bundle_path'], assets / 'peer_bundle.zip')
    shutil.copy2(broken['metadata_path'], assets / 'peer_bundle.json')
    broken_home = root / 'broken-device-home'
    broken_home.mkdir()
    report = execute('bootstrap', broken_home)
    assert report.get('peer_runtime_error') == 'RuntimeError', report
    assert report.get('peer_runtime_file') == 'peer_app.py', report
    assert 0 < report.get('peer_runtime_line', 0) <= 100000
    assert 'SECRET_CHILD_EXCEPTION_FIXTURE' not in json.dumps(report)
    assert str(broken_home) not in json.dumps(report)
    summary['child_startup_error_reported_without_exception_message'] = True
    # A failure before daemon launch has no runtime log. It must still cross
    # the signed installer and real Java loader boundary with a safe location.
    foreground_source = root / 'foreground-source'
    shutil.copytree(source, foreground_source)
    runtime = foreground_source / 'peer_app.py'
    original = runtime.read_text()
    needle = "    config = load_config(args.config)\n"
    assert original.count(needle) == 1
    runtime.write_text(original.replace(needle, needle +
        "    if args.action == 'start':\n        raise PermissionError('SECRET_FOREGROUND_EXCEPTION_FIXTURE')\n"))
    foreground = installer.build_bundle(foreground_source, root / 'foreground-peer.zip', private, public, version=1)
    shutil.copy2(foreground['bundle_path'], assets / 'peer_bundle.zip')
    shutil.copy2(foreground['metadata_path'], assets / 'peer_bundle.json')
    foreground_home = root / 'foreground-device-home'
    foreground_home.mkdir()
    report = execute('bootstrap', foreground_home)
    assert report.get('peer_runtime_error') == 'PermissionError', report
    assert report.get('peer_runtime_file') == 'peer_app.py', report
    assert 0 < report.get('peer_runtime_line', 0) <= 100000
    assert 'SECRET_FOREGROUND_EXCEPTION_FIXTURE' not in json.dumps(report)
    assert str(foreground_home) not in json.dumps(report)
    summary['foreground_startup_error_reported_without_runtime_log'] = True
    if args.build_apk:
        builder = source / 'tools/build_reporter_apk.py'
        base = [sys.executable, builder, '--sdk', args.sdk, '--public-key', public]
        incomplete = subprocess.run([*map(str, base), '--peer-bundle', str(bundle), '--output', str(root / 'incomplete.apk')],
                                    capture_output=True, text=True, timeout=30)
        assert incomplete.returncode != 0 and 'all three' in incomplete.stderr
        legacy_apk, peer_apk = root / 'legacy.apk', root / 'standalone.apk'
        run([*base, '--output', legacy_apk], timeout=240)
        run([*base, '--peer-bundle', bundle, '--peer-metadata', metadata, '--peer-public-key', public,
             '--output', peer_apk], timeout=240)
        for apk in (legacy_apk, peer_apk):
            info = json.loads(apk.with_suffix('.json').read_text())
            manifest = ET.parse(args.source / 'android/AndroidManifest.xml').getroot()
            android_namespace = '{http://schemas.android.com/apk/res/android}'
            assert (info['version_code'], info['version_name']) == (
                int(manifest.attrib[android_namespace + 'versionCode']), manifest.attrib[android_namespace + 'versionName'])
            with zipfile.ZipFile(apk) as archive:
                assert 'classes.dex' in archive.namelist()
                present = {'assets/peer_bundle.zip', 'assets/peer_bundle.json', 'assets/peer_release_key.json'}
                assert (present <= set(archive.namelist())) == (apk == peer_apk)
                if apk == peer_apk:
                    assert archive.read('assets/peer_bundle.zip') == bundle.read_bytes()
                    assert archive.read('assets/peer_bundle.json') == metadata.read_bytes()
                    assert archive.read('assets/device_manager.py') == (args.source / 'worker/device_manager.py').read_bytes()
        summary.update(real_apk_build=True, apk_version_matches_manifest=True, optional_assets_all_three_or_none=True,
                       signed_peer_bundle_exact_apk_bytes=True, apk_signed=False)
    else:
        summary['real_apk_build'] = False
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=HERE)
    parser.add_argument('--platform-source', type=Path, help='Explicit actual platform source for an unmerged fixture')
    parser.add_argument('--sdk', type=Path, required=True)
    parser.add_argument('--json-jar', type=Path, default=Path.home() / '.cache/syncslop/android-json.jar')
    parser.add_argument('--patch', type=Path, help='Apply finishing patch only inside the temporary source fixture')
    parser.add_argument('--build-apk', action='store_true', help='Build actual legacy and peer APKs with SDK build tools')
    parser.add_argument('--keep', type=Path, help='Keep a new fixture directory; it must not already exist')
    args = parser.parse_args()
    args.source, args.sdk, args.json_jar = args.source.resolve(), args.sdk.resolve(), args.json_jar.resolve()
    if args.platform_source:
        args.platform_source = args.platform_source.resolve()
    if args.patch:
        args.patch = args.patch.resolve()
    if args.keep:
        args.keep.mkdir(parents=True, exist_ok=False)
        result = verify(args, args.keep.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix='syncslop-peer-android-') as temporary:
            result = verify(args, Path(temporary))
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
