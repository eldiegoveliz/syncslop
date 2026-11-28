package dev.syncslop.reporter;
import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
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
 private static final String TERMUX_PERMISSION="com.termux.permission.RUN_COMMAND";
 private static final String TERMUX_SITE="https://github.com/termux/termux-app#installation";
 private SharedPreferences preferences;
 AppAppearance appearance;
 private ScrollView settingsScreen;
 private LinearLayout legacy;
 private PeerScreen peerScreen;
 private String screen, beforeSettings, openGuide="", openView="", openFolderName="";
 private String dispatchingAction="";
 private boolean openAfterStatus;
 private boolean requestedResumeCheck;
 private final SharedPreferences.OnSharedPreferenceChangeListener peerChanges=(prefs,key)->{
  if(key!=null&&key.startsWith("peer_")&&peerScreen!=null)peerScreen.refresh();
  if("peer_running_until".equals(key)&&openAfterStatus)scheduleQueuedOpen();
 };
 private TextView peerFolder;
 private TextView status, reportingStatus, updateStatus, engineStatus;
 private Switch automaticUpdates;
 private boolean refreshingUpdates;
 private String installedVersion="unknown";
 private final Handler handler=new Handler();
 private final Runnable update=new Runnable(){public void run(){
  SharedPreferences preferences=ReportService.prefs(MainActivity.this);
  boolean enabled=UpdateChoice.BUILTIN.equals(preferences.getString("update_mode",UpdateChoice.MANUAL))&&preferences.getBoolean("auto_updates",false)&&getPackageManager().canRequestPackageInstalls();
  if(automaticUpdates.isChecked()!=enabled){refreshingUpdates=true;try{automaticUpdates.setChecked(enabled);}finally{refreshingUpdates=false;}}
  String text=preferences.getString("peer_status","Standalone sync is not installed");
  if(!text.contentEquals(status.getText()))status.setText(text);
  if(!text.contentEquals(engineStatus.getText()))engineStatus.setText(text);
  String reporting=preferences.getString("status","Ready to connect")+"\n"+preferences.getString("termux_status","");
  if(!reporting.contentEquals(reportingStatus.getText()))reportingStatus.setText(reporting);
  String update=preferences.getString("update_status","");
  if(!update.contentEquals(updateStatus.getText()))updateStatus.setText(update);
  dispatchQueuedOpen();
  if(peerScreen!=null)peerScreen.refresh();
  handler.postDelayed(this,2000);
 }};
 @Override public void onCreate(Bundle state){
  preferences=ReportService.prefs(this);
  appearance=new AppAppearance(this,preferences);
  super.onCreate(state);
  if(Build.VERSION.SDK_INT>=30)getWindow().setDecorFitsSystemWindows(false);
  getWindow().getDecorView().setSystemUiVisibility(appearance.dark?0:
      android.view.View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR|android.view.View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
  String defaultScreen="home";
  screen=state==null?defaultScreen:state.getString("screen",defaultScreen);
  beforeSettings=state==null?defaultScreen:state.getString("before_settings",defaultScreen);
  openGuide=state==null?"":state.getString("open_guide","");
  openView=state==null?"":state.getString("open_view","");
  openFolderName=state==null?"":state.getString("open_folder","");
  buildSettings();
  if("settings".equals(screen))setContentView(settingsScreen);
  else showPeerScreen(screen);
  if(getIntent().getData()!=null&&"pair".equals(getIntent().getData().getHost())){
   showSettings();legacy.setVisibility(android.view.View.VISIBLE);server.requestFocus();
  }
  if(getIntent().getData()!=null&&"dashboard".equals(getIntent().getData().getHost()))handler.post(this::openDashboard);
 }

 private void buildSettings(){
  LinearLayout layout=PeerScreen.column(this);
  int padding=Math.round(24*getResources().getDisplayMetrics().density);
  layout.setPadding(padding,padding,padding,padding);
  settingsScreen=PeerScreen.createScroll(this);settingsScreen.addView(layout);
  button(layout,"‹  Back",()->showPeerScreen(beforeSettings));
  TextView title=new TextView(this);title.setText("Settings");title.setTextSize(36);title.setTextColor(appearance.ink);title.setTypeface(android.graphics.Typeface.DEFAULT,android.graphics.Typeface.BOLD);layout.addView(title);
  try{installedVersion=getPackageManager().getPackageInfo(getPackageName(),0).versionName;}catch(PackageManager.NameNotFoundException ignored){}
  TextView appearanceTitle=new TextView(this);
  appearanceTitle.setText("Appearance");appearanceTitle.setTextColor(appearance.muted);
  appearanceTitle.setPadding(0,padding,0,0);layout.addView(appearanceTitle);
  layout.addView(PeerScreen.actionRow(this,"Theme",appearance.theme.label,()->chooseAppearance(true)));
  layout.addView(PeerScreen.actionRow(this,"Accent color",appearance.color.label,()->chooseAppearance(false)));
  LinearLayout advanced=PeerScreen.column(this);advanced.setVisibility(android.view.View.GONE);
  button(layout,"Advanced device controls",()->advanced.setVisibility(advanced.getVisibility()==android.view.View.GONE?android.view.View.VISIBLE:android.view.View.GONE));
  layout.addView(advanced);
  button(advanced,"Choose setup data folder",()->{Intent picker=new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);picker.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);startActivityForResult(picker,13);});
  peerFolder=new TextView(this);showPeerFolder();advanced.addView(peerFolder);
  peerMetadata=new EditText(this);peerMetadata.setSingleLine(true);peerMetadata.setHint("Signed update channel (optional HTTPS)");peerMetadata.setText(ReportService.prefs(this).getString("peer_metadata_url",""));advanced.addView(peerMetadata);
  button(advanced,"Start sync",()->peerAction("start"));
  button(advanced,"Stop sync",()->peerAction("stop"));
  button(advanced,"Check device status",()->checkPeerStatus(true));
  button(advanced,"Repair Termux access",()->{ReportService.prefs(this).edit().putBoolean("peer_access_recheck",true).apply();installPeer();});
  button(advanced,"Check signed update",()->peerAction("check_update"));
  button(advanced,"Install signed update",()->new AlertDialog.Builder(this).setMessage("Install a verified sync update and restart? Device state and held approvals stay in place.").setPositiveButton("Update",(d,w)->peerAction("update")).setNegativeButton("Cancel",null).show());
  button(advanced,"Restore previous release",()->new AlertDialog.Builder(this).setMessage("Restore the previous source release while keeping current device state?").setPositiveButton("Restore",(d,w)->peerAction("rollback")).setNegativeButton("Cancel",null).show());
  legacy=new LinearLayout(this);legacy.setOrientation(1);legacy.setVisibility(android.view.View.GONE);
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
  reportingStatus=new TextView(this);legacy.addView(reportingStatus);
  LinearLayout updates=PeerScreen.column(this);updates.setVisibility(android.view.View.GONE);
  button(layout,"Updates",()->updates.setVisibility(updates.isShown()?android.view.View.GONE:android.view.View.VISIBLE));
  layout.addView(updates);
  TextView updateInfo=new TextView(this);updateInfo.setText("Choose who checks app updates. Manual checks run only when you tap. Obtainium manages the APK externally; the built-in updater uses your configured dashboard.");updates.addView(updateInfo);
  Spinner modes=new Spinner(this);
  modes.setAdapter(new ArrayAdapter<String>(this,android.R.layout.simple_spinner_dropdown_item,new String[]{"Manual", "External / Obtainium", "Built-in dashboard updater"}));
  String mode=ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL);
  modes.setSelection(UpdateChoice.EXTERNAL.equals(mode)?1:UpdateChoice.BUILTIN.equals(mode)?2:0);updates.addView(modes);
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
  button(updates,"Open releases / Obtainium source",()->startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse("https://github.com/eldiegoveliz/syncslop/releases"))));
  automaticUpdates=new Switch(this);automaticUpdates.setText("Check dashboard app updates automatically");automaticUpdates.setChecked(UpdateChoice.BUILTIN.equals(mode)&&ReportService.prefs(this).getBoolean("auto_updates",false));updates.addView(automaticUpdates);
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
  button(updates,"Check dashboard app update now",()->{
   if(UpdateChoice.EXTERNAL.equals(ReportService.prefs(this).getString("update_mode",UpdateChoice.MANUAL))){message("Obtainium manages app updates. Use its check control or open Releases.");return;}
   if(!getPackageManager().canRequestPackageInstalls()){startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,Uri.parse("package:"+getPackageName())),9);return;}
   Updater.check(this,true);
  });
  TextView engineInfo=new TextView(this);engineInfo.setText("The Termux sync engine updates separately from this app. Its matching signed release is bundled here. Updates preserve device settings, approvals, queued files, and partial transfers.");updates.addView(engineInfo);
  button(updates,"Check bundled engine version",()->peerAction("bundle_status"));
  button(updates,"Install bundled engine / retry",()->new AlertDialog.Builder(this).setMessage("Update the Termux engine when its current transfer batch finishes? Older engines need Stop sync first. Saved work resumes after restart.")
   .setPositiveButton("Update",(d,w)->{String pending=ReportService.prefs(this).getString("peer_update_request","");peerAction(pending.isEmpty()?"bundle_update":"resume_update");}).setNegativeButton("Cancel",null).show());
  Switch engineUpdates=new Switch(this);engineUpdates.setText("Keep Termux engine matched after app updates");engineUpdates.setChecked(ReportService.prefs(this).getBoolean("peer_auto_update",false));updates.addView(engineUpdates);
  engineUpdates.setOnCheckedChangeListener((button,checked)->{ReportService.prefs(this).edit().putBoolean("peer_auto_update",checked).apply();if(checked)peerAction("bundle_status");});
  button(updates,"License and notices",()->{try{message(new String(PeerTermuxAccess.asset(this,"NOTICE"),"UTF-8")+"\n\n"+new String(PeerTermuxAccess.asset(this,"LICENSE"),"UTF-8"));}catch(Exception error){message("GNU GPL version 3 only. See the source repository for LICENSE and NOTICE.");}});
  updateStatus=new TextView(this);updates.addView(updateStatus);
  engineStatus=new TextView(this);updates.addView(engineStatus);
  status=new TextView(this);status.setTextSize(14);status.setPadding(0,24,0,0);advanced.addView(status);
  TextView version=new TextView(this);version.setText("Version "+installedVersion);version.setTextSize(13);version.setTextColor(appearance.muted);
  version.setPadding(0,padding,0,0);layout.addView(version);
 }
 private void chooseAppearance(boolean theme){
  CharSequence[] labels;
  String[] values;
  int selected;
  if(theme){
   AppAppearance.Theme[] options=AppAppearance.Theme.values();
   labels=new CharSequence[options.length];values=new String[options.length];
   for(int i=0;i<options.length;i++){labels[i]=options[i].label;values[i]=options[i].id;}
   selected=appearance.theme.ordinal();
  }else{
   AppAppearance.Accent[] options=AppAppearance.Accent.values();
   labels=new CharSequence[options.length];values=new String[options.length];
   for(int i=0;i<options.length;i++){labels[i]=options[i].label;values[i]=options[i].id;}
   selected=appearance.color.ordinal();
  }
  new AlertDialog.Builder(this).setTitle(theme?"Theme":"Accent color")
   .setSingleChoiceItems(labels,selected,(dialog,which)->{
    dialog.dismiss();
    if(which==selected)return;
    savePeerOptions();
    preferences.edit().putString(theme?AppAppearance.THEME_KEY:AppAppearance.COLOR_KEY,values[which]).apply();
    recreate();
   }).setNegativeButton("Cancel",null).show();
 }

 private void showPeerFolder(){String path=ReportService.prefs(this).getString("peer_data_root","");peerFolder.setText(path.isEmpty()?"Data folder: new Syncslop-peer folder in Termux":"Data folder: "+new java.io.File(path).getName());}
 void showSettings(){
  if("settings".equals(screen))return;
  beforeSettings=screen;
  openAfterStatus=false;
  peerScreen=null;
  screen="settings";
  setContentView(settingsScreen);
  PeerScreen.reveal(settingsScreen.getChildAt(0),6);
 }

 void showPeerScreen(String destination){
  boolean animate=!destination.equals(screen);
  PeerScreen.Dock dock=peerScreen==null?null:peerScreen.dock;
  if("settings".equals(screen))savePeerOptions();
  screen=destination;
  peerScreen=new PeerScreen(this,destination,dock);
  setContentView(peerScreen.root);
  if(animate)peerScreen.revealContent();
 }

 void chooseMode(String mode){
  preferences.edit().putString("peer_setup_mode",mode).putBoolean("peer_guide_pending",true).apply();
  if(preferences.getBoolean("peer_enabled",false)){
   showPeerScreen("home");
   openFromHome();
  }else showPeerScreen("install");
 }

 boolean hasTermux(){
  try{return PeerTermuxAccess.supported(getPackageManager().getPackageInfo("com.termux",0).versionName);}
  catch(PackageManager.NameNotFoundException error){return false;}
 }

 void beginSetup(){
  if(preferences.getBoolean("peer_enabled",false)){
   showPeerScreen("home");
   if(preferences.getBoolean("peer_guide_pending",false))openFromHome();
   else openDevicePage("devices");
   return;
  }
  if(!hasTermux()){
   try{startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(TERMUX_SITE)));}
   catch(ActivityNotFoundException error){message("Open github.com/termux/termux-app in your browser to get Termux.");}
   return;
  }
  installPeer();
 }

 private void installPeer(){
  savePeerOptions();
  if(!hasTermux()){message("Install or update Termux, then return to Syncslop.");return;}
  preferences.edit().putBoolean("peer_install_pending",true).putString("peer_status","").apply();
  if(checkSelfPermission(TERMUX_PERMISSION)!=PackageManager.PERMISSION_GRANTED)
   requestPermissions(new String[]{TERMUX_PERMISSION},12);
  else continuePeerInstall();
 }

 private void continuePeerInstall(){
  if(preferences.getBoolean("peer_access_recheck",false)||!(preferences.getBoolean("peer_access_ready",false)||preferences.getBoolean("termux",false))){
   preferences.edit().putBoolean("peer_access_pending",true).apply();chooseHome();
  }else peerAction("prepare");
 }
 private void savePeerOptions(){
  preferences.edit().putString("peer_metadata_url",peerMetadata.getText().toString().trim()).apply();
 }

 boolean peerBusy(){
  return !dispatchingAction.isEmpty()||preferences.getLong("peer_running_until",0)>System.currentTimeMillis();
 }

 String activePeerAction(){
  if(!dispatchingAction.isEmpty())return dispatchingAction;
  return peerBusy()?preferences.getString("peer_active_action",""):"";
 }

 boolean openQueued(){return openAfterStatus;}

 private void scheduleQueuedOpen(){handler.post(this::dispatchQueuedOpen);}

 private void dispatchQueuedOpen(){
  if(!openAfterStatus||peerBusy()||PeerTermuxResult.foreground.get()!=this)return;
  openAfterStatus=false;
  if(PeerScreen.isRoot(screen))peerAction("open");
 }

 void openFromHome(){
  String guide=preferences.getBoolean("peer_guide_pending",false)?preferences.getString("peer_setup_mode",""):"";
  openControls("",guide,"");
 }

 void openDevicePage(String view){openControls(view,"","");}

 void openFolder(String name){openControls("folders","",name);}

 private void openControls(String view,String guide,String folderName){
  if(peerBusy()&&!"status".equals(activePeerAction()))return;
  openView=view;
  openGuide=guide;
  openFolderName=folderName;
  preferences.edit().putBoolean("peer_open_failed",false).apply();
  if(peerBusy()){
   openAfterStatus=true;
   if(peerScreen!=null)peerScreen.refresh();
  }else peerAction("open");
 }

 boolean canCheckPeerStatus(){return hasTermux()&&checkSelfPermission(TERMUX_PERMISSION)==PackageManager.PERMISSION_GRANTED;}

 void checkPeerStatus(boolean manual){
  if(!canCheckPeerStatus()){
   if(manual)message("To check this phone, allow Syncslop to use Termux in Android settings. You can also use Repair Termux access in Settings.");
   return;
  }
  peerAction("status");
 }

 private void peerAction(String action){
  if(peerBusy())return;
  if("settings".equals(screen))savePeerOptions();
  dispatchingAction=action;
  if(peerScreen!=null)peerScreen.refresh();
  new Thread(()->{
   String failure=null;
   try{PeerTermuxAccess.send(this,action);}
   catch(Exception error){
    if("status".equals(action))preferences.edit().putBoolean("peer_overview_failed",true).apply();
    else{
     if("open".equals(action))preferences.edit().putBoolean("peer_open_failed",true).apply();
     failure="Could not complete this step. Open Termux once, return to Syncslop, then try again.";
     preferences.edit().putString("peer_status",failure).putBoolean("peer_install_pending",false).apply();
    }
   }
   final String messageText=failure;
   runOnUiThread(()->{
    dispatchingAction="";
    dispatchQueuedOpen();
    if(peerScreen!=null)peerScreen.refresh();
    if(messageText!=null&&"settings".equals(screen))message(messageText);
   });
  },"syncslop-device-control").start();
 }

 void openPeerPage(String url){
  boolean guide="vault".equals(openGuide)||"sync".equals(openGuide);
  try{
   String route=guide?"&guide="+openGuide:("folders".equals(openView)||"devices".equals(openView))?"&view="+openView:"";
   if(!openFolderName.isEmpty())route+="&folder="+Uri.encode(openFolderName);
   startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(url+route+appearance.browserFragment())));
   if(guide){
    preferences.edit().putBoolean("peer_guide_pending",false).apply();
    openGuide="";
    showPeerScreen("home");
   }
  }catch(ActivityNotFoundException error){message("Install or enable a web browser to continue to your device controls.");}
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
 private void button(LinearLayout layout,String label,Runnable action){layout.addView(PeerScreen.actionRow(this,label,"",action));}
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
  if(request==12){if(granted.length>0&&granted[0]==PackageManager.PERMISSION_GRANTED)continuePeerInstall();else {
   preferences.edit().putBoolean("peer_install_pending",false).putString("peer_status","Permission is needed to set up this phone. If Android no longer asks, open Syncslop’s permissions in Android settings.").apply();
   if(!shouldShowRequestPermissionRationale(TERMUX_PERMISSION)){
    new AlertDialog.Builder(this).setMessage("Allow Syncslop to use Termux commands in Android settings. Then return here to try again.")
     .setPositiveButton("Open app settings",(dialog,which)->startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,Uri.parse("package:"+getPackageName()))))
     .setNegativeButton("Later",null).show();
   }
  }}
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
  if(request!=3)return;
  if(result!=RESULT_OK||data==null){
   if(preferences.getBoolean("peer_access_pending",false))preferences.edit().putBoolean("peer_access_pending",false)
    .putBoolean("peer_install_pending",false).putString("peer_status","Folder selection cancelled. Try again when you’re ready.").apply();
   return;
  }
  final Uri tree=data.getData();
  if(tree==null||!"com.termux.documents".equals(tree.getAuthority())||!"/data/data/com.termux/files/home".equals(DocumentsContract.getTreeDocumentId(tree))){
   preferences.edit().putBoolean("peer_install_pending",false).putBoolean("peer_access_pending",false).apply();
   message("Open the folder picker menu, select Termux, then tap Use this folder.");return;
  }
  final boolean peerAccess=preferences.getBoolean("peer_access_pending",false);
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
   if(peerAccess)ReportService.prefs(this).edit().putBoolean("peer_access_pending",false).putBoolean("peer_access_ready",true).putBoolean("peer_access_recheck",false).putString("peer_status","Termux access enabled. Preparing standalone sync…").apply();
   else ReportService.prefs(this).edit().putBoolean("termux",true).putString("termux_status","Termux access enabled. Collecting processes…").apply();
   // Termux caches this property and accepts its reload broadcast only while visible.
   runOnUiThread(()->{
    Intent open=getPackageManager().getLaunchIntentForPackage("com.termux");
    if(open==null){
     preferences.edit().putBoolean("peer_install_pending",false).putBoolean("peer_access_recheck",peerAccess).apply();
     message("Open Termux once, then return to Syncslop.");return;
    }
    startActivity(open);
    new Thread(()->{try{
     Thread.sleep(1500);
     Intent reload=new Intent("com.termux.app.reload_style");reload.setPackage("com.termux");
     reload.putExtra("com.termux.app.TermuxActivity.EXTRA_RECREATE_ACTIVITY",false);sendBroadcast(reload);
     Thread.sleep(500);if(peerAccess)PeerTermuxAccess.send(this,"prepare");else TermuxAccess.collect(this);
    }catch(Exception e){
     if(peerAccess)preferences.edit().putBoolean("peer_install_pending",false)
      .putString("peer_status","Open Termux, return to Syncslop, and try again.").apply();
     else preferences.edit().putString("termux_status",e.getMessage()).apply();
    }}).start();
   });
  }catch(Exception e){runOnUiThread(()->{
   if(peerAccess)preferences.edit().putBoolean("peer_install_pending",false).putBoolean("peer_access_pending",false)
    .putString("peer_status","Could not read Termux settings. Choose the Termux home folder and try again.").apply();
   else message(e.getMessage());
  });}}).start();
 }

 @Override public void onBackPressed(){
  if("settings".equals(screen))showPeerScreen(beforeSettings);
  else if("install".equals(screen)||"choice".equals(screen)||"folders".equals(screen)||"devices".equals(screen))showPeerScreen("home");
  else super.onBackPressed();
 }

 @Override protected void onSaveInstanceState(Bundle state){
  state.putString("screen",screen);state.putString("before_settings",beforeSettings);state.putString("open_guide",openGuide);state.putString("open_view",openView);state.putString("open_folder",openFolderName);
  super.onSaveInstanceState(state);
 }

 @Override protected void onResume(){
  super.onResume();
  PeerTermuxResult.foreground=new java.lang.ref.WeakReference<>(this);
  preferences.registerOnSharedPreferenceChangeListener(peerChanges);
  handler.post(update);
  if(preferences.getBoolean("peer_enabled",false)){
   if(!preferences.getString("peer_update_request","").isEmpty()||(!requestedResumeCheck&&preferences.getBoolean("peer_auto_update",false))){
    requestedResumeCheck=true;
    peerAction(preferences.getString("peer_update_request","").isEmpty()?"bundle_status":"resume_update");
   }else if(PeerScreen.isRoot(screen))checkPeerStatus(false);
  }
 }

 @Override protected void onPause(){
  PeerTermuxResult.foreground.clear();
  preferences.unregisterOnSharedPreferenceChangeListener(peerChanges);
  handler.removeCallbacks(update);
  super.onPause();
 }
}
