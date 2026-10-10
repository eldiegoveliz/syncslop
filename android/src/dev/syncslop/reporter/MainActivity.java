package dev.syncslop.reporter;
import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.*;
import android.provider.*;
import android.database.Cursor;
import android.widget.*;
import org.json.*;
import java.io.*;
import java.nio.charset.StandardCharsets;

public class MainActivity extends Activity {
 private EditText server,code;
 private TextView status;
 private Switch automaticUpdates;
 private boolean refreshingUpdates;
 private String installedVersion="unknown";
 private final Handler handler=new Handler();
 private final Runnable update=new Runnable(){public void run(){
  SharedPreferences preferences=ReportService.prefs(MainActivity.this);
  boolean enabled=preferences.getBoolean("auto_updates",false)&&getPackageManager().canRequestPackageInstalls();
  if(automaticUpdates.isChecked()!=enabled){refreshingUpdates=true;try{automaticUpdates.setChecked(enabled);}finally{refreshingUpdates=false;}}
  status.setText(preferences.getString("status","Ready to connect")+"\n"+preferences.getString("termux_status","Phone memory, battery, storage, and this app's process. Termux access is optional.")+"\n"+preferences.getString("update_status","Automatic updates are "+(enabled?"enabled":"off")+"."));
  handler.postDelayed(this,2000);
 }};
 @Override public void onCreate(Bundle state){
  super.onCreate(state);
  LinearLayout layout=new LinearLayout(this);layout.setOrientation(1);layout.setPadding(24,28,24,20);layout.setBackgroundColor(Color.rgb(246,248,252));
  ScrollView scroll=new ScrollView(this);scroll.addView(layout);setContentView(scroll);
  TextView title=new TextView(this);title.setText("Syncslop Reporter");title.setTextSize(26);title.setTextColor(Color.rgb(23,50,77));layout.addView(title);
  try{installedVersion=getPackageManager().getPackageInfo(getPackageName(),0).versionName;}catch(PackageManager.NameNotFoundException ignored){}
  TextView version=new TextView(this);version.setText("Version "+installedVersion);version.setTextSize(14);layout.addView(version);
  TextView intro=new TextView(this);intro.setText("Connect once. See your phone in your private dashboard. Reports are sent once a minute.");intro.setTextSize(16);intro.setPadding(0,12,0,20);layout.addView(intro);
  server=new EditText(this);server.setSingleLine(true);server.setHint("Dashboard address");server.setText(ReportService.prefs(this).getString("server",""));layout.addView(server);
  code=new EditText(this);code.setSingleLine(true);code.setHint("Setup code from the dashboard");layout.addView(code);
  if(getIntent().getData()!=null&&"syncslop".equals(getIntent().getData().getScheme())){
   String s=getIntent().getData().getQueryParameter("server"),c=getIntent().getData().getQueryParameter("code");if(s!=null)server.setText(s);if(c!=null)code.setText(c);
  }
  button(layout,"Connect phone",()->connect());
  button(layout,"Start reporting",()->startReporting());
  button(layout,"Stop reporting",()->{ReportService.prefs(this).edit().putBoolean("enabled",false).putString("status","Reporting stopped").apply();stopService(new Intent(this,ReportService.class));});
  button(layout,"Open dashboard",this::openDashboard);
  TextView termux=new TextView(this);termux.setText("Include your existing sync worker");termux.setTextSize(19);termux.setPadding(0,24,0,8);layout.addView(termux);
  TextView explanation=new TextView(this);explanation.setText("Select the Termux home folder itself and tap Use this folder. There is no need to find .ssh or any file inside it. Setup opens Termux briefly; return here with Back, even if it shows an old sftp> prompt. The collector runs separately.");layout.addView(explanation);
  button(layout,"Enable Termux process reporting",()->{
   try{getPackageManager().getPackageInfo("com.termux",0);
    if(checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{"com.termux.permission.RUN_COMMAND"},2);
    else chooseHome();
   }catch(Exception e){message("Termux is not installed or not visible to the reporter.");}
  });
  TextView updateTitle=new TextView(this);updateTitle.setText("App updates");updateTitle.setTextSize(19);updateTitle.setPadding(0,24,0,8);layout.addView(updateTitle);
  TextView updateInfo=new TextView(this);updateInfo.setText("Updates come from your dashboard and must have this app's signing key. Android may still ask you to confirm an install.");layout.addView(updateInfo);
  automaticUpdates=new Switch(this);automaticUpdates.setText("Automatic signed app updates");automaticUpdates.setChecked(ReportService.prefs(this).getBoolean("auto_updates",false)&&getPackageManager().canRequestPackageInstalls());layout.addView(automaticUpdates);
  automaticUpdates.setOnCheckedChangeListener((button,checked)->{
   if(refreshingUpdates)return;
   if(checked&&!getPackageManager().canRequestPackageInstalls()){
    automaticUpdates.setChecked(false);
    new AlertDialog.Builder(this).setMessage("Allow updates from Syncslop in Android's next screen, then return with Back.")
     .setPositiveButton("Open Android settings",(dialog,which)->startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+getPackageName())),8))
     .setNegativeButton("Cancel",null).show();
   }else{ReportService.prefs(this).edit().putBoolean("auto_updates",checked).putString("update_status",checked?"Automatic updates enabled":"Automatic updates disabled").apply();if(checked)Updater.check(this,true);}
  });
  button(layout,"Check app update",()->Updater.check(this,true));
  status=new TextView(this);status.setTextSize(14);status.setPadding(0,24,0,0);layout.addView(status);
  if(getIntent().getData()!=null&&"dashboard".equals(getIntent().getData().getHost()))handler.post(this::openDashboard);
 }
 private void openDashboard(){
  final String address=ReportService.prefs(this).contains("token")?ReportService.prefs(this).getString("server",""):server.getText().toString();
  new Thread(()->{try{
   String destination=Net.server(address);
   if(ReportService.prefs(this).contains("token")){
    JSONObject ticket=Net.post(destination,"/api/web-ticket",new JSONObject(),ReportService.prefs(this).getString("token",null));
    destination+="/#login="+ticket.getString("ticket");
   }
   final String url=destination;
   runOnUiThread(()->startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(url))));
  }catch(Exception e){runOnUiThread(()->message(e.getMessage()));}}).start();
 }
 private void button(LinearLayout layout,String label,Runnable action){Button b=new Button(this);b.setText(label);layout.addView(b);b.setOnClickListener(v->action.run());}
 private void message(String text){new AlertDialog.Builder(this).setMessage(text).setPositiveButton("OK",null).show();}
 private void connect(){
  final String enteredServer=server.getText().toString(),enteredCode=code.getText().toString().trim();
  new Thread(()->{try{
   String address=Net.server(enteredServer);JSONObject request=new JSONObject();request.put("code",enteredCode);
   JSONObject result=Net.post(address,"/api/enroll",request,null);
   if(!"phone".equals(result.getString("device")))throw new IOException("Get a phone setup code from the dashboard.");
   ReportService.prefs(this).edit().putString("server",address).putString("token",result.getString("token")).putString("status","Phone connected").commit();
   runOnUiThread(()->{code.setText("");startReporting();});
  }catch(Exception e){runOnUiThread(()->message(e.getMessage()));}}).start();
 }
 private void startReporting(){
  if(!ReportService.prefs(this).contains("token")){message("Use Connect phone first.");return;}
  if(Build.VERSION.SDK_INT>=33&&checkSelfPermission("android.permission.POST_NOTIFICATIONS")!=PackageManager.PERMISSION_GRANTED){requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},1);return;}
  ReportService.prefs(this).edit().putBoolean("enabled",true).apply();
  try{startForegroundService(new Intent(this,ReportService.class));}catch(Exception e){message(e.getMessage());}
 }
 @Override public void onRequestPermissionsResult(int request,String[] permissions,int[] granted){
  super.onRequestPermissionsResult(request,permissions,granted);
  if(request==1&&granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)startReporting();
  if(request==2&&granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)chooseHome();
 }
 private void chooseHome(){Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);picker.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);picker.putExtra(DocumentsContract.EXTRA_INITIAL_URI,DocumentsContract.buildDocumentUri("com.termux.documents","/data/data/com.termux/files/home"));startActivityForResult(picker,3);}
 private Uri child(Uri tree,Uri parent,String wanted) throws Exception{
  Uri children=DocumentsContract.buildChildDocumentsUriUsingTree(tree,DocumentsContract.getDocumentId(parent));
  try(Cursor cursor=getContentResolver().query(children,new String[]{DocumentsContract.Document.COLUMN_DOCUMENT_ID,DocumentsContract.Document.COLUMN_DISPLAY_NAME},null,null,null)){
   while(cursor!=null&&cursor.moveToNext())if(wanted.equals(cursor.getString(1)))return DocumentsContract.buildDocumentUriUsingTree(tree,cursor.getString(0));
  }return null;
 }
 @Override protected void onActivityResult(int request,int result,Intent data){
  super.onActivityResult(request,result,data);
  if(request==8){if(getPackageManager().canRequestPackageInstalls())automaticUpdates.setChecked(true);else message("Updates remain off. You can enable them later.");return;}
  if(request!=3||result!=RESULT_OK||data==null)return;
  final Uri tree=data.getData();
  if(tree==null||!"com.termux.documents".equals(tree.getAuthority())||!"/data/data/com.termux/files/home".equals(DocumentsContract.getTreeDocumentId(tree))){message("Choose the home folder under Termux in the folder picker.");return;}
  new Thread(()->{try{
   Uri home=DocumentsContract.buildDocumentUriUsingTree(tree,DocumentsContract.getTreeDocumentId(tree));
   Uri dot=child(tree,home,".termux");if(dot==null)dot=DocumentsContract.createDocument(getContentResolver(),home,DocumentsContract.Document.MIME_TYPE_DIR,".termux");
   Uri properties=child(tree,dot,"termux.properties");String existing="";
   if(properties!=null){try(InputStream input=getContentResolver().openInputStream(properties)){ByteArrayOutputStream bytes=new ByteArrayOutputStream();byte[] buffer=new byte[4096];int n;while((n=input.read(buffer))!=-1){bytes.write(buffer,0,n);if(bytes.size()>65536)throw new IOException("Termux settings are unexpectedly large");}existing=bytes.toString("UTF-8");}}
   else properties=DocumentsContract.createDocument(getContentResolver(),dot,"text/plain","termux.properties");
   String updated=existing.replaceAll("(?m)^\\s*allow-external-apps\\s*=.*$", "allow-external-apps = true");
   if(!java.util.regex.Pattern.compile("(?m)^\\s*allow-external-apps\\s*=\\s*true\\s*$").matcher(updated).find())updated+="\nallow-external-apps = true\n";
   if(!updated.equals(existing)){
    if(!existing.isEmpty()&&child(tree,dot,"termux.properties.before-syncslop")==null){Uri backup=DocumentsContract.createDocument(getContentResolver(),dot,"text/plain","termux.properties.before-syncslop");try(OutputStream out=getContentResolver().openOutputStream(backup,"wt")){out.write(existing.getBytes(StandardCharsets.UTF_8));}}
    try(OutputStream out=getContentResolver().openOutputStream(properties,"wt")){out.write(updated.getBytes(StandardCharsets.UTF_8));}
   }
   ReportService.prefs(this).edit().putBoolean("termux",true).putString("termux_status","Termux access enabled. Collecting processes…").apply();
   // Termux caches this property and accepts its reload broadcast only while visible.
   runOnUiThread(()->{
    Intent open=getPackageManager().getLaunchIntentForPackage("com.termux");
    if(open==null){message("Open Termux once, then return to Syncslop.");return;}
    startActivity(open);
    new Thread(()->{try{
     Thread.sleep(1500);
     Intent reload=new Intent("com.termux.app.reload_style");reload.setPackage("com.termux");
     reload.putExtra("com.termux.app.TermuxActivity.EXTRA_RECREATE_ACTIVITY",false);sendBroadcast(reload);
     Thread.sleep(500);TermuxAccess.collect(this);
    }catch(Exception e){ReportService.prefs(this).edit().putString("termux_status",e.getMessage()).apply();}}).start();
   });
  }catch(Exception e){runOnUiThread(()->message(e.getMessage()));}}).start();
 }
 @Override protected void onResume(){super.onResume();handler.post(update);}
 @Override protected void onPause(){handler.removeCallbacks(update);super.onPause();}
}
