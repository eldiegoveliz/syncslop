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
 private EditText server,code,peerMetadata;
 private TextView peerFolder;
 private TextView status;
 private Switch automaticUpdates;
 private boolean refreshingUpdates;
 private String installedVersion="unknown";
 private final Handler handler=new Handler();
 private final Runnable update=new Runnable(){public void run(){
  SharedPreferences preferences=ReportService.prefs(MainActivity.this);
  boolean enabled=UpdateChoice.BUILTIN.equals(preferences.getString("update_mode",UpdateChoice.MANUAL))&&preferences.getBoolean("auto_updates",false)&&getPackageManager().canRequestPackageInstalls();
  if(automaticUpdates.isChecked()!=enabled){refreshingUpdates=true;try{automaticUpdates.setChecked(enabled);}finally{refreshingUpdates=false;}}
  String text=preferences.getString("peer_status","Standalone sync is not installed");
  if(preferences.contains("token")||preferences.getBoolean("enabled",false)||preferences.getBoolean("termux",false))text+="\n"+preferences.getString("status","Ready to connect")+"\n"+preferences.getString("termux_status","")+"\n"+preferences.getString("update_status","");
  status.setText(text);
  handler.postDelayed(this,2000);
 }};
 @Override public void onCreate(Bundle state){
  super.onCreate(state);
  LinearLayout layout=new LinearLayout(this);layout.setOrientation(1);layout.setPadding(24,28,24,20);layout.setBackgroundColor(Color.rgb(246,248,252));
  ScrollView scroll=new ScrollView(this);scroll.addView(layout);setContentView(scroll);
  TextView title=new TextView(this);title.setText("Syncslop Reporter");title.setTextSize(26);title.setTextColor(Color.rgb(23,50,77));layout.addView(title);
  try{installedVersion=getPackageManager().getPackageInfo(getPackageName(),0).versionName;}catch(PackageManager.NameNotFoundException ignored){}
  TextView version=new TextView(this);version.setText("Version "+installedVersion);version.setTextSize(14);layout.addView(version);
  TextView peerTitle=new TextView(this);peerTitle.setText("Sync your devices");peerTitle.setTextSize(21);layout.addView(peerTitle);
  TextView peerInfo=new TextView(this);peerInfo.setText("Install once, then connect and pair devices on the local page. Start in a new folder; your existing worker stays in place.");layout.addView(peerInfo);
  button(layout,"Install standalone sync",this::installPeer);
  button(layout,"Choose peer data folder",()->{Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);picker.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);startActivityForResult(picker,13);});
  peerFolder=new TextView(this);showPeerFolder();layout.addView(peerFolder);
  button(layout,"Open local page",()->peerAction("open"));
  LinearLayout advanced=new LinearLayout(this);advanced.setOrientation(1);advanced.setVisibility(android.view.View.GONE);
  button(layout,"More controls",()->advanced.setVisibility(advanced.getVisibility()==android.view.View.GONE?android.view.View.VISIBLE:android.view.View.GONE));layout.addView(advanced);
  peerMetadata=new EditText(this);peerMetadata.setSingleLine(true);peerMetadata.setHint("Signed update channel (optional HTTPS)");peerMetadata.setText(ReportService.prefs(this).getString("peer_metadata_url",""));advanced.addView(peerMetadata);
  button(advanced,"Start sync",()->peerAction("start"));
  button(advanced,"Stop sync",()->peerAction("stop"));
  button(advanced,"Sync status",()->peerAction("status"));
  button(advanced,"Repair Termux access",()->{ReportService.prefs(this).edit().putBoolean("peer_access_recheck",true).apply();installPeer();});
  button(advanced,"Check signed update",()->peerAction("check_update"));
  button(advanced,"Install signed update",()->new AlertDialog.Builder(this).setMessage("Install a verified sync update and restart? Device state and held approvals stay in place.").setPositiveButton("Update",(d,w)->peerAction("update")).setNegativeButton("Cancel",null).show());
  button(advanced,"Restore previous release",()->new AlertDialog.Builder(this).setMessage("Restore the previous source release while keeping current device state?").setPositiveButton("Restore",(d,w)->peerAction("rollback")).setNegativeButton("Cancel",null).show());
  LinearLayout legacy=new LinearLayout(this);legacy.setOrientation(1);legacy.setVisibility(android.view.View.GONE);
  button(layout,"Existing dashboard reporting",()->legacy.setVisibility(legacy.getVisibility()==android.view.View.GONE?android.view.View.VISIBLE:android.view.View.GONE));layout.addView(legacy);
  TextView intro=new TextView(this);intro.setText("Connect once. See your phone in your private dashboard. Reports are sent once a minute.");intro.setTextSize(16);intro.setPadding(0,12,0,20);legacy.addView(intro);
  server=new EditText(this);server.setSingleLine(true);server.setHint("Dashboard address");server.setText(ReportService.prefs(this).getString("server",""));legacy.addView(server);
  code=new EditText(this);code.setSingleLine(true);code.setHint("Setup code from the dashboard");legacy.addView(code);
  if(getIntent().getData()!=null&&"syncslop".equals(getIntent().getData().getScheme())){
   String s=getIntent().getData().getQueryParameter("server"),c=getIntent().getData().getQueryParameter("code");if(s!=null)server.setText(s);if(c!=null)code.setText(c);
  }
  button(legacy,"Connect phone",()->connect());
  button(legacy,"Start reporting",()->startReporting());
  button(legacy,"Stop reporting",()->{ReportService.prefs(this).edit().putBoolean("enabled",false).putString("status","Reporting stopped").apply();stopService(new Intent(this,ReportService.class));});
  button(legacy,"Open dashboard",this::openDashboard);
  TextView termux=new TextView(this);termux.setText("Include your existing sync worker");termux.setTextSize(19);termux.setPadding(0,24,0,8);legacy.addView(termux);
  TextView explanation=new TextView(this);explanation.setText("Select the Termux home folder itself and tap Use this folder. There is no need to find .ssh or any file inside it. Setup opens Termux briefly; return here with Back, even if it shows an old sftp> prompt. The collector runs separately.");legacy.addView(explanation);
  button(legacy,"Enable Termux process reporting",()->{
   ReportService.prefs(this).edit().putBoolean("peer_access_pending",false).apply();
   try{getPackageManager().getPackageInfo("com.termux",0);
    if(checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{"com.termux.permission.RUN_COMMAND"},2);
    else chooseHome();
   }catch(Exception e){message("Termux is not installed or not visible to the reporter.");}
  });
  TextView updateTitle=new TextView(this);updateTitle.setText("Updates");updateTitle.setTextSize(19);updateTitle.setPadding(0,24,0,8);layout.addView(updateTitle);
  TextView updateInfo=new TextView(this);updateInfo.setText("Choose who checks app updates. Manual checks run only when you tap. Obtainium manages the APK externally; the built-in updater uses your configured dashboard.");layout.addView(updateInfo);
  Spinner modes=new Spinner(this);
  modes.setAdapter(new ArrayAdapter<String>(this,android.R.layout.simple_spinner_dropdown_item,new String[]{"Manual", "External / Obtainium", "Built-in dashboard updater"}));
  String mode=ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL);
  modes.setSelection(UpdateChoice.EXTERNAL.equals(mode)?1:UpdateChoice.BUILTIN.equals(mode)?2:0);layout.addView(modes);
  modes.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener(){
   public void onNothingSelected(AdapterView<?> parent){}
   public void onItemSelected(AdapterView<?> parent,android.view.View view,int position,long id){
    String selected=position==1?UpdateChoice.EXTERNAL:position==2?UpdateChoice.BUILTIN:UpdateChoice.MANUAL;
    SharedPreferences prefs=ReportService.prefs(MainActivity.this);
    if(!selected.equals(prefs.getString("update_mode",UpdateChoice.MANUAL))){
     prefs.edit().putString("update_mode",selected).putBoolean("auto_updates",false).apply();
     Updater.cancel(MainActivity.this);
    }
   }
  });
  button(layout,"Open releases / Obtainium source",()->startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse("https://github.com/eldiegoveliz/syncslop/releases"))));
  automaticUpdates=new Switch(this);automaticUpdates.setText("Check dashboard app updates automatically");automaticUpdates.setChecked(UpdateChoice.BUILTIN.equals(mode)&&ReportService.prefs(this).getBoolean("auto_updates",false));layout.addView(automaticUpdates);
  automaticUpdates.setOnCheckedChangeListener((button,checked)->{
   if(refreshingUpdates)return;
   if(checked&&!UpdateChoice.BUILTIN.equals(ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL))){automaticUpdates.setChecked(false);message("Select Built-in dashboard updater first.");return;}
   if(checked&&!getPackageManager().canRequestPackageInstalls()){
    automaticUpdates.setChecked(false);
    new AlertDialog.Builder(this).setMessage("Allow installs from Syncslop in Android settings, then return with Back.")
     .setPositiveButton("Open Android settings",(dialog,which)->startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+getPackageName())),8))
     .setNegativeButton("Cancel",null).show();
   }else{if(!checked)Updater.cancel(this);ReportService.prefs(this).edit().putBoolean("auto_updates",checked).putString("update_status",checked?"Dashboard update checks enabled":"Automatic app checks disabled").apply();if(checked)Updater.check(this,false);}
  });
  button(layout,"Check dashboard app update now",()->{
   if(UpdateChoice.EXTERNAL.equals(ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL))){message("Obtainium manages app updates. Use its check control or open Releases.");return;}
   if(!getPackageManager().canRequestPackageInstalls()){startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+getPackageName())),9);return;}
   Updater.check(this,true);
  });
  TextView engineInfo=new TextView(this);engineInfo.setText("The Termux sync engine updates separately from this app. Its matching signed release is bundled here. Updates preserve device settings, approvals, queued files, and partial transfers.");layout.addView(engineInfo);
  button(layout,"Check bundled engine version",()->peerAction("bundle_status"));
  button(layout,"Install bundled engine / retry",()->new AlertDialog.Builder(this).setMessage("Update the Termux engine when its current transfer batch finishes? Older engines need Stop sync first. Saved work resumes after restart.")
   .setPositiveButton("Update",(d,w)->{String pending=ReportService.prefs(this).getString("peer_update_request","");peerAction(pending.isEmpty()?"bundle_update":"resume_update");}).setNegativeButton("Cancel",null).show());
  Switch engineUpdates=new Switch(this);engineUpdates.setText("Keep Termux engine matched after app updates");engineUpdates.setChecked(ReportService.prefs(this).getBoolean("peer_auto_update",false));layout.addView(engineUpdates);
  engineUpdates.setOnCheckedChangeListener((button,checked)->{ReportService.prefs(this).edit().putBoolean("peer_auto_update",checked).apply();if(checked)peerAction("bundle_status");});
  button(layout,"License and notices",()->{try{message(new String(PeerTermuxAccess.asset(this,"NOTICE"),"UTF-8")+"\n\n"+new String(PeerTermuxAccess.asset(this,"LICENSE"),"UTF-8"));}catch(Exception error){message("GNU GPL version 3 only. See the source repository for LICENSE and NOTICE.");}});
  status=new TextView(this);status.setTextSize(14);status.setPadding(0,24,0,0);layout.addView(status);
  if(getIntent().getData()!=null&&"dashboard".equals(getIntent().getData().getHost()))handler.post(this::openDashboard);
 }
 private void showPeerFolder(){String path=ReportService.prefs(this).getString("peer_data_root","");peerFolder.setText(path.isEmpty()?"Data folder: new Syncslop-peer folder in Termux":"Data folder: "+new java.io.File(path).getName());}
 private void installPeer(){
  savePeerOptions();
  try{
   if(!PeerTermuxAccess.supported(getPackageManager().getPackageInfo("com.termux",0).versionName)){message("Install Termux 0.109 or newer from its official source, then return here.");return;}
   ReportService.prefs(this).edit().putBoolean("peer_install_pending",true).apply();
   if(checkSelfPermission("com.termux.permission.RUN_COMMAND")!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{"com.termux.permission.RUN_COMMAND"},12);
   else continuePeerInstall();
  }catch(Exception error){message("Install Termux from its official source, then return here to finish setup.");}
 }
 private void continuePeerInstall(){
  SharedPreferences prefs=ReportService.prefs(this);
  if(prefs.getBoolean("peer_access_recheck",false)||!(prefs.getBoolean("peer_access_ready",false)||prefs.getBoolean("termux",false))){
   ReportService.prefs(this).edit().putBoolean("peer_access_pending",true).apply();chooseHome();
  }else peerAction("prepare");
 }
 private void savePeerOptions(){ReportService.prefs(this).edit().putString("peer_metadata_url",peerMetadata.getText().toString().trim()).apply();}
 private void peerAction(String action){savePeerOptions();new Thread(()->{try{PeerTermuxAccess.send(this,action);}catch(Exception e){String failure="Sync setup could not start ("+e.getClass().getSimpleName()+"). Tap Install standalone sync to enable Termux access.";ReportService.prefs(this).edit().putLong("peer_running_until",0).putString("peer_status",failure).apply();runOnUiThread(()->message(failure));}}).start();}
 void openPeerPage(String url){startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(url)));}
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
  if(request==12){if(granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)continuePeerInstall();else ReportService.prefs(this).edit().putBoolean("peer_install_pending",false).apply();}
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
  if(request==9){if(getPackageManager().canRequestPackageInstalls())Updater.check(this,true);return;}
  if(request==8){if(getPackageManager().canRequestPackageInstalls())automaticUpdates.setChecked(true);else message("Updates remain off. You can enable them later.");return;}
  if(request==13&&result==RESULT_OK&&data!=null){
   Uri selected=data.getData();if(selected==null)return;
   String path="",id=DocumentsContract.getTreeDocumentId(selected);
   if("com.termux.documents".equals(selected.getAuthority())&&id.startsWith("/"))path=id;
   else if("com.android.externalstorage.documents".equals(selected.getAuthority())){
    String[] parts=id.split(":",2);
    if(parts.length==2&&parts[0].equals("primary"))path="/storage/emulated/0/"+parts[1];
    else if(parts.length==2&&parts[0].matches("[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}"))path="/storage/"+parts[0]+"/"+parts[1];
   }
   if(path.isEmpty()||java.util.Arrays.asList(path.split("/")).contains("..")){message("Choose a shared-storage, SD-card, or Termux folder. Termux must also have write access; the installer checks it.");return;}
   ReportService.prefs(this).edit().putString("peer_data_root",path).apply();showPeerFolder();message("Selected peer data folder. Install checks Termux write access and requires an empty destination.");return;
  }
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
   final boolean peerAccess=ReportService.prefs(this).getBoolean("peer_access_pending",false);
   if(peerAccess)ReportService.prefs(this).edit().putBoolean("peer_access_pending",false).putBoolean("peer_access_ready",true).putBoolean("peer_access_recheck",false).putString("peer_status","Termux access enabled. Preparing standalone sync…").apply();
   else ReportService.prefs(this).edit().putBoolean("termux",true).putString("termux_status","Termux access enabled. Collecting processes…").apply();
   // Termux caches this property and accepts its reload broadcast only while visible.
   runOnUiThread(()->{
    Intent open=getPackageManager().getLaunchIntentForPackage("com.termux");
    if(open==null){message("Open Termux once, then return to Syncslop.");return;}
    startActivity(open);
    new Thread(()->{try{
     Thread.sleep(1500);
     Intent reload=new Intent("com.termux.app.reload_style");reload.setPackage("com.termux");
     reload.putExtra("com.termux.app.TermuxActivity.EXTRA_RECREATE_ACTIVITY",false);sendBroadcast(reload);
     Thread.sleep(500);if(peerAccess)PeerTermuxAccess.send(this,"prepare");else TermuxAccess.collect(this);
    }catch(Exception e){ReportService.prefs(this).edit().putString("termux_status",e.getMessage()).apply();}}).start();
   });
  }catch(Exception e){runOnUiThread(()->message(e.getMessage()));}}).start();
 }
 @Override protected void onResume(){super.onResume();PeerTermuxResult.foreground=new java.lang.ref.WeakReference<>(this);handler.post(update);
  SharedPreferences prefs=ReportService.prefs(this);
  if(prefs.getBoolean("peer_enabled",false))peerAction(prefs.getString("peer_update_request","").isEmpty()?"bundle_status":"resume_update");
 }
 @Override protected void onPause(){PeerTermuxResult.foreground.clear();handler.removeCallbacks(update);super.onPause();}
}
