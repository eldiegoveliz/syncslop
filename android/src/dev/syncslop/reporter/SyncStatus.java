package dev.syncslop.reporter;

import android.content.Context;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** Version-one status contract. No persisted success cache. */
final class SyncStatus {
 /** A first check with no result after CHECK_LIMIT_MS is reported as unanswered, never left as "checking". */
 static final long MAX_AGE_MS=90000, FUTURE_SKEW_MS=30000, CHECK_LIMIT_MS=25000;
 /** Issues kept per sample. The server's own "more" flag still marks a longer list. */
 static final int MAX_ISSUES=200;
 final String state,title,detail;
 final long sampledAt;
 final Long lastSuccessAt;
 final int pendingChecks,retryingPaths;
 final List<Collection> collections;
 final boolean phoneOnline,laptopOnline,hasSample;
 final Relay relay;
 JSONArray deliveries;
 ServerReach.Problem problem=ServerReach.Problem.NONE;
 /** Network this phone had when the check failed. */
 ServerReach.Link link=ServerReach.Link.UNKNOWN;
 final List<SyncIssue> issues;
 final boolean moreIssues;

 static final class Relay {
  final long capacity, queuedBytes, savedBytes;
  final int waiting, saved, oversized;
  final String state, mode;
  Relay(JSONObject value) throws JSONException {
   capacity=integer(value,"capacity");
   queuedBytes=integer(value,"bytes");
   savedBytes=integer(value,"saved_bytes");
   waiting=count(value,"waiting");
   saved=count(value,"saved");
   oversized=count(value,"oversized");
   state=text(value,"state");
   mode=text(value,"mode");
   if(capacity<=0||queuedBytes<0||savedBytes<0||savedBytes>capacity||oversized>waiting)
    throw new JSONException("Invalid relay totals");
  }
 }

 static final class Collection {
  final String name,state,lastError;
  final boolean reviewRequired;
  final int pendingChecks,retryingPaths;
  final Long lastSuccessAt;
  Collection(JSONObject value) throws JSONException {
   name=text(value,"name");state=state(value);
   pendingChecks=count(value,"pending_checks");retryingPaths=count(value,"retrying_paths");
   lastSuccessAt=nullableTime(value,"last_success_at");
   lastError=nullableText(value,"last_error");
   reviewRequired="required".equals(value.opt("review"));
  }
 }
 private SyncStatus(String state,String title,String detail,long sampledAt,Long lastSuccessAt,
                    int pendingChecks,int retryingPaths,List<Collection> collections,
                    boolean phoneOnline,boolean laptopOnline,boolean hasSample,Relay relay,
                    List<SyncIssue> issues,boolean moreIssues){
  this.state=state;this.title=title;this.detail=detail;this.sampledAt=sampledAt;this.lastSuccessAt=lastSuccessAt;
  this.pendingChecks=pendingChecks;this.retryingPaths=retryingPaths;
  this.collections=Collections.unmodifiableList(collections);
  this.phoneOnline=phoneOnline;this.laptopOnline=laptopOnline;this.hasSample=hasSample;
  this.relay=relay;
  this.issues=Collections.unmodifiableList(issues);this.moreIssues=moreIssues;
 }
 static SyncStatus fetch(String server,String token){
  try{return parse(Net.post(server,"/api/sync-status",new JSONObject(),token));}
  catch(Exception error){return failure(error);}
 }
 /** Never exposes network, auth, or parser error text; keeps only what kind of failure it was. */
 static SyncStatus failure(Exception error){
  if(error instanceof Net.ResponseException){
   int code=((Net.ResponseException)error).status;
   return failed(code==401||code==403?ServerReach.Problem.REFUSED:ServerReach.Problem.UNEXPECTED);
  }
  return error instanceof JSONException?failed(ServerReach.Problem.UNEXPECTED):disconnected();
 }
 static SyncStatus parse(JSONObject value) throws JSONException {
  if(integer(value,"version")!=1)throw new JSONException("Unsupported sync status version");
  String state=state(value),title=text(value,"title"),detail=text(value,"detail");
  long sampled=integer(value,"sampled_at");
  if(sampled<=0||sampled>Long.MAX_VALUE/1000)throw new JSONException("Invalid sample time");
  Long success=nullableTime(value,"last_success_at");
  int pending=count(value,"pending_checks"),retrying=count(value,"retrying_paths");
  JSONArray rows=value.getJSONArray("collections");
  List<Collection> collections=new ArrayList<>();
  for(int i=0;i<rows.length();i++)collections.add(new Collection(rows.getJSONObject(i)));
  JSONObject devices=value.getJSONObject("devices");
  JSONObject relay=value.optJSONObject("phone_relay");
  JSONObject problemList=value.optJSONObject("issues");
  JSONArray rowsWithIssues=problemList==null?null:problemList.optJSONArray("items");
  List<SyncIssue> issues=new ArrayList<>();
  boolean more=problemList!=null&&problemList.optBoolean("more");
  if(rowsWithIssues!=null){
   more=more||rowsWithIssues.length()>MAX_ISSUES;
   for(int i=0;i<Math.min(MAX_ISSUES,rowsWithIssues.length());i++){
    try{issues.add(new SyncIssue(rowsWithIssues.getJSONObject(i)));}
    catch(JSONException ignored){more=true;}
   }
  }
  SyncStatus result = new SyncStatus(state,title,detail,sampled,success,pending,retrying,collections,
   online(devices,"phone"),online(devices,"laptop"),true,relay==null?null:new Relay(relay),issues,more);
  result.deliveries=value.optJSONArray("deliveries");
  return result;
 }
 private static boolean online(JSONObject devices,String name) throws JSONException {
  Object value=devices.getJSONObject(name).get("online");
  if(!(value instanceof Boolean))throw new JSONException("Invalid device availability");
  return (Boolean)value;
 }
 private static long integer(JSONObject value,String key) throws JSONException {
  Object number=value.get(key);
  if(!(number instanceof Integer)&&!(number instanceof Long))throw new JSONException("Invalid integer");
  return ((Number)number).longValue();
 }
 private static int count(JSONObject value,String key) throws JSONException {
  long number=integer(value,key);
  if(number<0||number>Integer.MAX_VALUE)throw new JSONException("Invalid count");
  return (int)number;
 }
 private static Long nullableTime(JSONObject value,String key) throws JSONException {
  if(value.get(key)==JSONObject.NULL)return null;
  long number=integer(value,key);
  if(number<0||number>Long.MAX_VALUE/1000)throw new JSONException("Invalid success time");
  return number;
 }
 private static String text(JSONObject value,String key) throws JSONException {
  Object text=value.get(key);
  if(!(text instanceof String))throw new JSONException("Invalid status text");
  return (String)text;
 }
 private static String nullableText(JSONObject value,String key) throws JSONException {
  return value.get(key)==JSONObject.NULL?null:text(value,key);
 }
 private static String state(JSONObject value) throws JSONException {
  String state=text(value,"state");
  switch(state){
   case "syncing":case "up_to_date":case "retrying":case "attention":
   case "waiting":case "paused":case "unknown":return state;
   default:throw new JSONException("Invalid sync state");
  }
 }
 static SyncStatus local(String state,String title,String detail){
  return new SyncStatus(state,title,detail,0,null,0,0,new ArrayList<>(),false,false,false,null,
   Collections.emptyList(),false);
 }
 static SyncStatus checking(){return local("unknown","Checking sync status","Waiting for a fresh response from your dashboard.").because(ServerReach.Problem.CHECKING);}
 static SyncStatus disconnected(){return failed(ServerReach.Problem.UNREACHABLE);}
 private SyncStatus because(ServerReach.Problem problem){this.problem=problem;return this;}
 static SyncStatus paused(){return local("unknown","Sync status monitoring paused","Start reporting to resume status updates. Your sync worker may still be running.").because(ServerReach.Problem.PAUSED);}
 private static SyncStatus failed(ServerReach.Problem problem){return local("unknown","Sync status disconnected","Cannot reach your dashboard. Sync status is unknown; trying again shortly.").because(problem);}
 static SyncStatus stale(){return local("unknown","Sync status unknown","The latest sync status is too old. Waiting for a fresh response.");}
 boolean fresh(long nowMillis){
  long age=nowMillis-sampledAt*1000;
  return hasSample&&age>=-FUTURE_SKEW_MS&&age<MAX_AGE_MS;
 }
 static String label(String state){
  switch(state){
   case "syncing":return "Syncing";
   case "up_to_date":return "Up to date";
   case "retrying":return "Retrying sync";
   case "attention":return "Sync needs attention";
   case "waiting":return "Waiting to sync";
   case "paused":return "Sync paused";
   default:return "Sync status unknown";
  }
 }
 String checks(Context context){return context.getString(R.string.sync_checks_detail,pendingChecks,retryingPaths);}
 // Notifications never use server titles, details, collection names, or error strings.
 String notificationTitle(Context context){return AppText.status(context,hasSample?label(state):title);}
 String notificationText(Context context){
  if(!hasSample)return AppText.status(context,detail);
  if(relay!=null){
   if("waiting_space".equals(relay.state))return context.getResources().getQuantityString(R.plurals.vps_queue_notification,relay.waiting,relay.waiting);
   if("oversized".equals(relay.state))return context.getResources().getQuantityString(R.plurals.vps_limit_notification,relay.oversized,relay.oversized);
   if(relay.saved>0&&!laptopOnline)return context.getResources().getQuantityString(R.plurals.vps_saved_notification,relay.saved,relay.saved);
  }
  switch(state){
   case "syncing":case "retrying":return checks(context);
   case "up_to_date":return context.getString(R.string.no_sync_work);
   case "attention":case "paused":return context.getString(R.string.open_for_details);
   case "waiting":return context.getString(R.string.waiting_devices_or_worker);
   default:return context.getString(R.string.waiting_confirmed_status);
  }
 }

 /** Monotonic expiry also covers sleep and clock changes; credentials scope every sample. */
 static final class Feed {
  private String server,token;
  private SyncStatus value=checking();
  private long receivedAt;
  private String waitingFor;
  private long waitingSince;
  synchronized void reset(){server=null;token=null;value=checking();receivedAt=0;waitingFor=null;}
  synchronized long attemptedAt(){return server==null?0:receivedAt;}
  synchronized void accept(String server,String token,SyncStatus value,long elapsedMillis){
   this.server=server;this.token=token;this.value=value;receivedAt=elapsedMillis;
  }
  synchronized SyncStatus current(String server,String token,long nowMillis,long elapsedMillis){
   if(this.server==null||!this.server.equals(server)||this.token==null||!this.token.equals(token)){
    String wanted=server+"\n"+token;
    if(!wanted.equals(waitingFor)){waitingFor=wanted;waitingSince=elapsedMillis;}
    return elapsedMillis-waitingSince<CHECK_LIMIT_MS?checking():disconnected();
   }
   waitingFor=null;
   if(!value.hasSample)return value;
   long age=elapsedMillis-receivedAt;
   return age<0||age>=MAX_AGE_MS||!value.fresh(nowMillis)?stale():value;
  }
 }
}
