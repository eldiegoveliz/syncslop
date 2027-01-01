#!/usr/bin/env python3
"""Run the real Java Termux handoff/callback and its generated Python in an isolated home."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request

SOURCE = Path(__file__).resolve().parents[1]
JSON_URL = ('https://repo.maven.apache.org/maven2/com/vaadin/external/google/android-json/'
            '0.0.20131108.vaadin1/android-json-0.0.20131108.vaadin1.jar')
JSON_SHA256 = 'dfb7bae2f404cfe0b72b4d23944698cb716b7665171812a0a4d0f5926c0fac79'

# Only the Android IPC/storage boundary is mocked. Both production Java classes,
# Android's JSON implementation, and the resulting Python program actually run.
STUBS = {
    'android/content/BroadcastReceiver.java': '''package android.content;
public abstract class BroadcastReceiver {public abstract void onReceive(Context context,Intent intent);}
''',
    'android/os/Bundle.java': '''package android.os;
import java.util.*;
public class Bundle {
 private final Map<String,Object> values=new HashMap<>();
 public void putString(String key,String value){values.put(key,value);}
 public void putInt(String key,int value){values.put(key,value);}
 public int getInt(String key,int fallback){return values.containsKey(key)?(Integer)values.get(key):fallback;}
 public String getString(String key,String fallback){return values.containsKey(key)?(String)values.get(key):fallback;}
}''',
    'android/content/SharedPreferences.java': '''package android.content;
public interface SharedPreferences {
 long getLong(String key,long fallback);
 String getString(String key,String fallback);
 Editor edit();
 interface Editor {Editor putLong(String key,long value);Editor putString(String key,String value);void apply();}
}''',
    'android/content/res/AssetManager.java': '''package android.content.res;
import java.io.*;import java.nio.file.*;
public class AssetManager {
 private final Path root;
 public AssetManager(Path value){root=value;}
 public InputStream open(String name)throws IOException{return Files.newInputStream(root.resolve(name));}
}''',
    'android/content/Context.java': '''package android.content;
import java.nio.file.*;import java.util.*;import android.content.res.AssetManager;
public class Context {
 public final Map<String,Object> values=new HashMap<>();public Intent started;public Path assets;
 private final SharedPreferences prefs=new SharedPreferences(){
  public long getLong(String key,long fallback){return values.containsKey(key)?(Long)values.get(key):fallback;}
  public String getString(String key,String fallback){return values.containsKey(key)?(String)values.get(key):fallback;}
  public Editor edit(){return new Editor(){
   public Editor putLong(String key,long value){values.put(key,value);return this;}
   public Editor putString(String key,String value){values.put(key,value);return this;}
   public void apply(){}
  };}
 };
 public SharedPreferences getSharedPreferences(String name,int mode){return prefs;}
 public AssetManager getAssets(){return new AssetManager(assets);}
 public int checkSelfPermission(String permission){return 0;}
 public ComponentName startForegroundService(Intent value){started=value;return new ComponentName("com.termux","service");}
}''',
    'android/content/Intent.java': '''package android.content;
import java.util.*;import android.os.*;
public class Intent {
 public final Map<String,Object> extras=new HashMap<>();public String action,packageName,className;
 public Intent(String value){action=value;}
 public Intent(Context context,Class<?> type){}
 public Intent setClassName(String pkg,String cls){packageName=pkg;className=cls;return this;}
 public Intent putExtra(String key,String value){extras.put(key,value);return this;}
 public Intent putExtra(String key,String[] value){extras.put(key,value);return this;}
 public Intent putExtra(String key,boolean value){extras.put(key,value);return this;}
 public Intent putExtra(String key,Parcelable value){extras.put(key,value);return this;}
 public Intent putExtra(String key,Bundle value){extras.put(key,value);return this;}
 public Bundle getBundleExtra(String key){return (Bundle)extras.get(key);}
}''',
    'android/app/PendingIntent.java': '''package android.app;
import android.content.*;import android.os.*;
public class PendingIntent implements Parcelable {
 public static final int FLAG_UPDATE_CURRENT=134217728,FLAG_MUTABLE=33554432;
 public static PendingIntent getBroadcast(Context context,int code,Intent intent,int flags){return new PendingIntent();}
 public int describeContents(){return 0;}
 public void writeToParcel(Parcel parcel,int flags){}
}''',
    'dev/syncslop/reporter/ReportService.java': '''package dev.syncslop.reporter;
import android.content.*;
final class ReportService {static SharedPreferences prefs(Context context){return context.getSharedPreferences("reporter",0);}}
''',
    'dev/syncslop/reporter/Net.java': '''package dev.syncslop.reporter;
final class Net {static String server(String value){return value;}}
''',
    'dev/syncslop/reporter/VerifyTermux.java': '''package dev.syncslop.reporter;
import android.content.*;import android.os.*;import java.nio.file.*;import org.json.*;
public final class VerifyTermux {
 static String read(String path)throws Exception{return new String(Files.readAllBytes(Paths.get(path)),"UTF-8");}
 public static void main(String[] args)throws Exception{
  Context context=new Context();
  context.values.put("token","fixture");
  context.values.put("server","fixture-server");
  if(args[0].equals("privacy")){
   TermuxAccess.collect(context,null);
   if(context.started!=null)throw new AssertionError("default consent");
   context.values.put("diagnostic_server","different-server");
   TermuxAccess.collect(context,null);
   if(context.started!=null)throw new AssertionError("consent destination");
   Bundle pending=new Bundle();pending.putString("stdout","{}");
   new TermuxResult().onReceive(context,new Intent("result").putExtra("result",pending));
   if(context.values.containsKey("termux_status"))throw new AssertionError("late callback");
   System.out.println("{}");return;
  }
  context.values.put("diagnostic_server","fixture-server");
  if(args[0].equals("collect")){
   context.assets=Paths.get(args[1]);context.values.put("server",read(args[2]));context.values.put("diagnostic_server",read(args[2]));
   String operation=args.length>4?read(args[4]):null;
   try{TermuxAccess.collect(context,operation);}catch(java.io.IOException error){
    if(!args[3].equals("oversized"))throw error;
    System.out.println("{\\"oversized_rejected\\":true}");return;
   }
   if(!context.started.action.equals("com.termux.RUN_COMMAND")||!context.started.packageName.equals("com.termux")||
      !context.started.className.equals("com.termux.app.RunCommandService")||
      !context.started.extras.get("com.termux.RUN_COMMAND_PATH").equals("/data/data/com.termux/files/usr/bin/python")||
      !context.started.extras.get("com.termux.RUN_COMMAND_BACKGROUND").equals(true)||
      !context.started.extras.containsKey("com.termux.RUN_COMMAND_PENDING_INTENT"))throw new AssertionError("handoff");
   String[] command=(String[])context.started.extras.get("com.termux.RUN_COMMAND_ARGUMENTS");
   if(command.length!=2||!command[0].equals("-c")||ReportService.prefs(context).getLong("termux_running_until",0)<=System.currentTimeMillis())throw new AssertionError("command");
   Files.write(Paths.get(args[3]),command[1].getBytes("UTF-8"));
   TermuxAccess.collect(context,operation);
   System.out.println(new JSONObject().put("command_bytes",command[1].getBytes("UTF-8").length));
  }else{
   context.values.put("termux_report","previous process report");context.values.put("termux_at",12L);
   context.values.put("management_report","previous management report");context.values.put("management_at",12L);
   context.values.put("termux_running_until",System.currentTimeMillis()+120000);
   JSONObject input=new JSONObject(read(args[1]));Bundle result=new Bundle();
   result.putInt("exitCode",input.optInt("exitCode",0));result.putInt("err",input.optInt("err",-1));
   result.putString("stdout",input.optString("stdout",""));result.putString("stderr",input.optString("stderr",""));
   result.putString("errmsg",input.optString("errmsg",""));
   new TermuxResult().onReceive(context,new Intent("result").putExtra("result",result));
   System.out.println(new JSONObject(context.values));
  }
 }
}''',
}


def run(command, **kwargs):
    result = subprocess.run([str(value) for value in command], capture_output=True, text=True, timeout=30, **kwargs)
    if result.returncode:
        # Commands may contain generated code; tracebacks may echo credentials.
        raise RuntimeError('Verification subprocess failed (exit %d)' % result.returncode)
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', type=Path, required=True)
    parser.add_argument('--json-jar', type=Path, default=Path.home() / '.cache/syncslop/android-json.jar')
    args = parser.parse_args()
    if not args.json_jar.exists():
        data = urllib.request.urlopen(JSON_URL, timeout=20).read(128 * 1024)
        if hashlib.sha256(data).hexdigest() != JSON_SHA256:
            raise RuntimeError('Android JSON dependency digest differs')
        args.json_jar.parent.mkdir(parents=True, exist_ok=True)
        args.json_jar.write_bytes(data)
    if hashlib.sha256(args.json_jar.read_bytes()).hexdigest() != JSON_SHA256:
        raise RuntimeError('Android JSON dependency digest differs')
    android = args.sdk / 'platforms/android-35/android.jar'
    with tempfile.TemporaryDirectory(prefix='syncslop-termux-check-') as temporary:
        root = Path(temporary)
        stubs = root / 'stubs'
        for name, value in STUBS.items():
            path = stubs / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        java_source = SOURCE / 'android/src/dev/syncslop/reporter'

        def compile_java(folder, access):
            folder.mkdir()
            run(['javac', '-J-Xmx64m', '--release', '8', '-cp', str(args.json_jar) + ':' + str(android),
                 '-d', folder, *sorted(stubs.rglob('*.java')), access, java_source / 'TermuxResult.java', java_source / 'DiagnosticConsent.java'])

        classes = root / 'classes'
        compile_java(classes, java_source / 'TermuxAccess.java')

        def java(mode, *values, compiled=classes):
            return json.loads(run(['java', '-Xmx64m', '-cp', ':'.join(map(str, (compiled, args.json_jar, android))),
                                   'dev.syncslop.reporter.VerifyTermux', mode, *values]))

        assets = root / 'assets'
        assets.mkdir()
        for name in ('device_manager.py', 'resource_report.py'):
            shutil.copy2(SOURCE / name, assets / name)
        (assets / 'release_key.json').write_text(json.dumps({'n': 'f' * 512, 'e': 65537}))
        server = root / 'server'
        server.write_text('http://127.0.0.1:1/a/"/\\/雪')
        program = root / 'program.py'

        def collect(operation=None, compiled=classes, asset_root=assets):
            values = [asset_root, server, program]
            if operation is not None:
                path = root / 'operation.json'
                path.write_text(json.dumps(operation, ensure_ascii=False))
                values.append(path)
            return java('collect', *values, compiled=compiled)

        def python(home):
            home.mkdir(exist_ok=True)
            result = subprocess.run([sys.executable, '-c', program.read_text()], capture_output=True, text=True,
                                    timeout=20, env={**os.environ, 'HOME': str(home)})
            return result

        def callback(stdout='', **values):
            path = root / 'callback.json'
            path.write_text(json.dumps({'stdout': stdout, **values}))
            result = java('result', path)
            assert result['termux_running_until'] == 0
            return result

        java("privacy")
        summary = {"default_off_and_stale_consent": "passed"}
        summary.update(collect())
        result = python(root / 'fresh-home')
        assert result.returncode == 0
        report = json.loads(result.stdout)
        assert report['processes'] and len(report['processes']) <= 24
        assert not report['management']['available'] and 'termux_diagnostic' not in report
        received = callback(result.stdout)
        assert received['termux_status'] == 'Termux connected' and received['termux_at'] > 12
        assert received['management_at'] > 12
        summary['real_helpers_and_callback'] = 'passed'

        broken_home = root / 'broken-home'
        state = broken_home / '.local/state/syncslop-manager'
        state.mkdir(parents=True)
        secret = 'TEST_CREDENTIAL_DO_NOT_PERSIST_12345'
        (state / 'local.json').write_text(secret)
        result = python(broken_home)
        assert result.returncode == 0 and secret not in result.stdout and secret not in result.stderr
        report = json.loads(result.stdout)
        assert report['processes'] and report['termux_diagnostic']['error'] == 'JSONDecodeError'
        assert not report['management']['available']
        received = callback(result.stdout)
        assert received['termux_at'] > 12 and 'JSONDecodeError' in received['termux_status']
        summary['resources_survive_corrupt_manager_state'] = 'passed'

        # Check all embedded inputs and source injection with exact Unicode,
        # quotes, slash/backslash, booleans and JSON values; no live operation.
        manager_source = '''# source/slash/雪\\comment
class Manager:
 def ensure_ready(self):pass
 def execute(self,command):self.command=command
 def probe(self):return {'server':self.server,'key':SYNCSLOP_RELEASE_KEY,'source':SYNCSLOP_MANAGER_SOURCE,'operation':self.command}
def manager_for(device,server):
 manager=Manager();manager.server=server;return manager
'''
        (assets / 'device_manager.py').write_text(manager_source)
        key = {'n': 'abc/"/\\/雪', 'e': 65537, 'test': True}
        (assets / 'release_key.json').write_text(json.dumps(key, ensure_ascii=False))
        operation = {'id': 'test', 'args': {'path': '/a/"/\\/雪', 'enabled': True, 'value': None}}
        collect(operation)
        result = python(root / 'transport-home')
        assert result.returncode == 0
        management = json.loads(result.stdout)['management']
        assert management == {'server': server.read_text(), 'key': key, 'source': manager_source, 'operation': operation}
        summary['source_key_server_operation_fidelity'] = 'passed'

        (assets / 'device_manager.py').write_text('raise PermissionError("' + secret + '")\n')
        collect()
        result = python(root / 'failed-manager-home')
        report = json.loads(result.stdout)
        assert result.returncode == 0 and report['processes'] and secret not in result.stdout
        assert report['termux_diagnostic']['error'] == 'PermissionError'
        (assets / 'resource_report.py').write_text('raise RuntimeError("' + secret + '")\n')
        collect()
        result = python(root / 'failed-resources-home')
        received = callback(result.stdout)
        assert received['termux_at'] == 12 and received['management_at'] > 12
        assert received['termux_status'].startswith('Termux resources failed (RuntimeError')
        assert secret not in json.dumps(received)
        summary['independent_failures_preserve_usable_reports'] = 'passed'

        bad_results = [
            {'exitCode': 1, 'err': -1, 'stderr': '  File "' + secret + '", line 45\nValueError: ' + secret,
             'errmsg': secret},
            {'err': 7, 'errmsg': secret},
            {'stdout': '{"credential":"' + secret + '",broken}'},
            {'stdout': secret * 12000},
            {'stdout': json.dumps({'processes': [{}] * 25})},
            {'stdout': json.dumps({'termux_diagnostic': {'stage': secret, 'error': secret, 'line': 10}})},
        ]
        for value in bad_results:
            received = callback(**value)
            assert secret not in json.dumps(received) and received['termux_at'] == 12
        received = callback(**bad_results[0])
        assert received['termux_status'] == 'Termux helper failed (exit 1, ValueError at line 45)'
        summary['bounded_credential_safe_callback_diagnostics'] = 'passed'

        (assets / 'device_manager.py').write_text('x' * 100000)
        assert java('collect', assets, server, 'oversized')['oversized_rejected']
        summary['argument_budget_guard'] = 'passed'
        summary['real_queue_and_device_state_untouched'] = True
        print(json.dumps(summary, sort_keys=True))


if __name__ == '__main__':
    main()
