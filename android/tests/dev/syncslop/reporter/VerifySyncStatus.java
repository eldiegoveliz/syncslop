package dev.syncslop.reporter;

import org.json.*;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;

/** Host checks run with the real Android-compatible JSON implementation and Net. */
public final class VerifySyncStatus {
 private static final long NOW=1800000000L, ELAPSED=100000;
 private static final String SERVER="https://status.invalid",TOKEN="synthetic-phone-token";
 private static final String PRIVATE="/private/fixture/secret.txt";
 private static final String[] STATES={"syncing","up_to_date","retrying","attention","waiting","paused","unknown"};
 private static int assertions;
 private static String reply;
 private static int code=200;
 private static boolean networkFailure;
 private static Connection connection;
 private static void require(boolean value,String message){assertions++;if(!value)throw new AssertionError(message);}
 private static JSONObject fixture(String state) throws Exception {
  JSONObject collection=new JSONObject().put("name","Documents").put("state",state)
   .put("pending_checks",3).put("retrying_paths",2).put("last_success_at",NOW-60).put("last_error",JSONObject.NULL);
  return new JSONObject().put("version",1).put("state",state).put("title","Server title")
   .put("detail","Server detail").put("sampled_at",NOW).put("last_success_at",NOW-60)
   .put("pending_checks",7).put("retrying_paths",2).put("collections",new JSONArray().put(collection))
   .put("devices",new JSONObject().put("phone",new JSONObject().put("online",true)).put("laptop",new JSONObject().put("online",false)));
 }
 private static void rejects(JSONObject value,String message) throws Exception {
  try{SyncStatus.parse(value);throw new AssertionError("Accepted "+message);}catch(JSONException expected){assertions++;}
 }
 private static void unknown(SyncStatus value,String message){require("unknown".equals(value.state)&&!value.hasSample&&value.lastSuccessAt==null&&value.collections.isEmpty(),message);}
 private static SyncStatus read(SyncStatus.Feed feed,long wall,long elapsed){return feed.current(SERVER,TOKEN,wall,elapsed);}
 private static void parser() throws Exception {
  for(String state:STATES){
   SyncStatus value=SyncStatus.parse(fixture(state));
   require(state.equals(value.state)&&value.hasSample,"state "+state);
   require(value.title.equals("Server title")&&value.detail.equals("Server detail"),"server strings");
   require(value.pendingChecks==7&&value.retryingPaths==2,"counts");
   require(value.phoneOnline&&!value.laptopOnline,"device availability");
   require(value.lastSuccessAt==NOW-60&&value.sampledAt==NOW,"timestamps");
   SyncStatus.Collection row=value.collections.get(0);
   require(row.name.equals("Documents")&&row.state.equals(state)&&row.pendingChecks==3&&row.retryingPaths==2&&row.lastError==null,"collection");
   require(!value.notificationText().contains("%")&&!value.notificationText().contains("files"),"no invented progress");
   JSONObject privateValue=fixture(state).put("title",PRIVATE).put("detail",PRIVATE);
   privateValue.getJSONArray("collections").getJSONObject(0).put("name",PRIVATE).put("last_error",PRIVATE);
   value=SyncStatus.parse(privateValue);
   require(!value.notificationTitle().contains(PRIVATE)&&!value.notificationText().contains(PRIVATE),"notification privacy "+state);
  }
  JSONObject value=fixture("waiting").put("last_success_at",JSONObject.NULL).put("collections",new JSONArray());
  require(SyncStatus.parse(value).lastSuccessAt==null,"no success yet / no collections");
  value=fixture("retrying");value.getJSONArray("collections").getJSONObject(0).put("last_success_at",JSONObject.NULL).put("last_error","Retry later");
  require(SyncStatus.parse(value).collections.get(0).lastError.equals("Retry later"),"nullable collection fields");
  for(String field:new String[]{"version","state","title","detail","sampled_at","last_success_at","pending_checks","retrying_paths","collections","devices"}){
   value=fixture("up_to_date");value.remove(field);rejects(value,"missing "+field);
  }
  for(String field:new String[]{"name","state","pending_checks","retrying_paths","last_success_at","last_error"}){
   value=fixture("up_to_date");value.getJSONArray("collections").getJSONObject(0).remove(field);rejects(value,"missing collection "+field);
  }
  for(Object bad:new Object[]{-1,1.25,"7",JSONObject.NULL,2147483648L})rejects(fixture("syncing").put("pending_checks",bad),"invalid count");
  rejects(fixture("syncing").put("retrying_paths",-1),"negative retries");
  rejects(fixture("syncing").put("version",2),"future version");
  rejects(fixture("syncing").put("version","1"),"string version");
  rejects(fixture("invalid"),"unexpected state");
  rejects(fixture("syncing").put("title",JSONObject.NULL),"null title");
  rejects(fixture("syncing").put("sampled_at",0),"zero timestamp");
  rejects(fixture("syncing").put("sampled_at",Long.MAX_VALUE),"overflow timestamp");
  rejects(fixture("syncing").put("last_success_at",-1),"negative success");
  value=fixture("syncing");value.getJSONObject("devices").getJSONObject("phone").put("online","true");rejects(value,"string boolean");
  value=fixture("syncing");value.getJSONObject("devices").remove("laptop");rejects(value,"missing laptop");
  JSONObject relay=new JSONObject().put("capacity",1000000000).put("bytes",20).put("saved_bytes",980000000)
   .put("waiting",2).put("saved",1).put("oversized",0).put("state","waiting_space").put("mode","lazy");
  value=fixture("waiting").put("phone_relay",relay);
  SyncStatus staged=SyncStatus.parse(value);
  require(staged.relay.waiting==2&&staged.relay.savedBytes==980000000&&staged.relay.mode.equals("lazy"),"relay totals");
  require(staged.notificationText().equals("2 files queued on phone · Waiting for VPS space"),"capacity notification");
  relay.put("state","saved");
  require(SyncStatus.parse(value).notificationText().contains("verified on VPS"),"offline receipt notification");
  relay.put("saved_bytes",1000000001);
  rejects(value,"relay above capacity");
  JSONObject blocked=new JSONObject().put("collection","documents").put("path","private/mi micro")
   .put("kind","excluded_child").put("action","quarantine").put("source","laptop")
   .put("destination","phone").put("related","private/mi micro/large file").put("attempts",109);
  JSONObject conflict=new JSONObject().put("collection","documents").put("path","both edits").put("kind","conflict");
  JSONObject tooBig=new JSONObject().put("collection","documents").put("path","large video").put("kind","relay_oversized")
   .put("action","put").put("source","phone").put("destination","laptop").put("bytes",2000000000L);
  value=fixture("attention").put("issues",new JSONObject().put("items",new JSONArray().put(blocked)
   .put(conflict).put(tooBig).put(new JSONObject())).put("more",false));
  SyncStatus detailed=SyncStatus.parse(value);
  require(detailed.issues.size()==3&&detailed.moreIssues,"malformed row leaves other issues intact");
  require(detailed.issues.get(0).direction().equals("Remove on Phone · change from Laptop"),"deletion direction");
  require(detailed.issues.get(0).related.endsWith("large file")&&detailed.issues.get(0).attempts==109,"directory blocker");
  require(detailed.issues.get(1).direction().equals("Compare Phone and Laptop"),"conflict direction");
  require(detailed.issues.get(2).nextStep().contains("from Phone to Laptop"),"manual copy direction");
  require(!detailed.notificationText().contains("mi micro"),"operation path stays out of notifications");
 }
 private static void freshness() throws Exception {
  SyncStatus good=SyncStatus.parse(fixture("up_to_date"));
  require(good.fresh(NOW*1000),"fresh sample");
  require(good.fresh(NOW*1000+89999),"age just below limit");
  require(!good.fresh(NOW*1000+90000),"stale sample boundary");
  require(good.fresh(NOW*1000-30000)&&!good.fresh(NOW*1000-30001),"clock skew boundary");
  SyncStatus.Feed feed=new SyncStatus.Feed();
  unknown(read(feed,NOW*1000,ELAPSED),"starts unknown");
  feed.accept(SERVER,TOKEN,good,ELAPSED);
  require(read(feed,NOW*1000,ELAPSED)==good,"fresh success published");
  unknown(feed.current(SERVER,"different-token",NOW*1000,ELAPSED),"re-enrollment");
  unknown(feed.current("https://other.invalid",TOKEN,NOW*1000,ELAPSED),"different server");
  unknown(read(feed,NOW*1000+90000,ELAPSED+90000),"sample expires");
  unknown(read(feed,NOW*1000,ELAPSED+90000),"monotonic expiry despite wall clock change");
  unknown(read(feed,NOW*1000,ELAPSED-1),"monotonic clock reset");
  feed.accept(SERVER,TOKEN,good,ELAPSED+90000);
  unknown(read(feed,NOW*1000+90000,ELAPSED+90000),"repeated stale response cannot renew success");
  feed.accept(SERVER,TOKEN,good,ELAPSED);
  feed.accept(SERVER,TOKEN,SyncStatus.disconnected(),ELAPSED+1);
  unknown(read(feed,NOW*1000,ELAPSED+1),"failure immediately replaces success");
  feed.accept(SERVER,TOKEN,good,ELAPSED+2);
  require(read(feed,NOW*1000,ELAPSED+2)==good,"recovery");
  feed.reset();unknown(read(feed,NOW*1000,ELAPSED+3),"stop/restart clears success");
 }
 private static final class Connection extends HttpURLConnection {
  final ByteArrayOutputStream sent=new ByteArrayOutputStream();
  boolean disconnected;
  Connection(URL url){super(url);}
  public void connect(){}
  public void disconnect(){disconnected=true;}
  public boolean usingProxy(){return false;}
  public OutputStream getOutputStream() throws IOException {if(networkFailure)throw new SocketTimeoutException(PRIVATE);return sent;}
  public int getResponseCode(){return code;}
  public InputStream getInputStream(){return new ByteArrayInputStream(reply.getBytes(StandardCharsets.UTF_8));}
  public InputStream getErrorStream(){return getInputStream();}
 }
 private static void transport() throws Exception {
  URL.setURLStreamHandlerFactory(protocol->"https".equals(protocol)?new URLStreamHandler(){
   protected URLConnection openConnection(URL url){return connection=new Connection(url);}
  }:null);
  reply=fixture("up_to_date").toString();
  SyncStatus good=SyncStatus.fetch(SERVER,TOKEN);
  require(good.hasSample&&"up_to_date".equals(good.state),"Net to parser");
  require(connection.getURL().toString().equals(SERVER+"/api/sync-status"),"status endpoint");
  require(connection.getRequestMethod().equals("POST"),"POST");
  require(connection.sent.toString("UTF-8").equals("{}"),"empty object body");
  require(connection.getRequestProperty("Authorization").equals("Bearer "+TOKEN),"authentication");
  require(connection.getConnectTimeout()==10000&&connection.getReadTimeout()==10000,"bounded network wait");
  require(connection.disconnected,"connection closed");
  SyncStatus.Feed feed=new SyncStatus.Feed();feed.accept(SERVER,TOKEN,good,ELAPSED);
  for(int failure:new int[]{401,403,404,503}){
   code=failure;reply=new JSONObject().put("error",PRIVATE).toString();
   SyncStatus failed=SyncStatus.fetch(SERVER,TOKEN);unknown(failed,"HTTP failure "+failure);
   require(!failed.notificationText().contains(PRIVATE),"HTTP error privacy");
   feed.accept(SERVER,TOKEN,failed,ELAPSED+1);unknown(read(feed,NOW*1000,ELAPSED+1),"HTTP failure clears success");
  }
  code=200;reply="not JSON "+PRIVATE;unknown(SyncStatus.fetch(SERVER,TOKEN),"malformed JSON");
  reply=fixture("up_to_date").put("version",2).toString();unknown(SyncStatus.fetch(SERVER,TOKEN),"unsupported response");
  networkFailure=true;unknown(SyncStatus.fetch(SERVER,TOKEN),"timeout");require(connection.disconnected,"timeout cleanup");
  networkFailure=false;reply=fixture("syncing").toString();require(SyncStatus.fetch(SERVER,TOKEN).state.equals("syncing"),"network recovery");
 }
 public static void main(String[] args) throws Exception {
  parser();freshness();transport();
  System.out.println("Sync status: "+assertions+" checks passed (parser, freshness, auth/body, errors, privacy, recovery)");
 }
}
