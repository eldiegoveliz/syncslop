package dev.syncslop.reporter;

import android.content.Context;
import org.json.JSONException;
import org.json.JSONObject;

final class SyncIssue {
 final String collection, path, kind, action, source, destination, related;
 final long bytes;
 final int attempts;
 final boolean excluded, paused;

 SyncIssue(JSONObject value) throws JSONException {
  collection=required(value,"collection",64);
  path=required(value,"path",640);
  kind=required(value,"kind",32);
  action=optional(value,"action",32);
  source=deviceId(optional(value,"source",16));
  destination=deviceId(optional(value,"destination",16));
  related=optional(value,"related",640);
  bytes=Math.max(0,value.optLong("bytes",0));
  attempts=Math.max(0,value.optInt("attempts",0));
  excluded=value.optBoolean("policy_excluded",false);
  paused=value.optBoolean("paused",false);
 }

 private static String required(JSONObject value,String name,int max) throws JSONException {
  String text=optional(value,name,max);
  if(text.isEmpty())throw new JSONException("Missing operation detail");
  return text;
 }

 private static String optional(JSONObject value,String name,int max) throws JSONException {
  if(!value.has(name))return "";
  Object field=value.get(name);
  if(!(field instanceof String))throw new JSONException("Invalid operation detail");
  String text=(String)field;
  if(text.length()>max)throw new JSONException("Operation detail is too long");
  // Keep the exact file path for copying. Reject control characters and render
  // directional controls as escapes so a path cannot impersonate its route.
  StringBuilder safe=new StringBuilder();
  for(int i=0;i<text.length();i++){
   char cp=text.charAt(i);
   if(Character.isISOControl(cp))throw new JSONException("Invalid operation text");
   if(cp==0x061c||cp==0x200e||cp==0x200f||(cp>=0x202a&&cp<=0x202e)||(cp>=0x2066&&cp<=0x2069))
    safe.append(String.format(java.util.Locale.ROOT,"\\u%04x",(int)cp));
   else safe.append(cp);
  }
  return safe.toString();
 }

 private static String deviceId(String name){
  return "laptop".equals(name)||"phone".equals(name)?name:"";
 }

 private static String device(Context context,String name){
  return context.getString("laptop".equals(name)?R.string.laptop:R.string.phone);
 }

 String direction(Context context){
  if("conflict".equals(kind)||"conflict".equals(action))return context.getString(R.string.compare_phone_laptop);
  if(!source.isEmpty()&&!destination.isEmpty()&&!source.equals(destination)){
   String from=device(context,source),to=device(context,destination);
   if("quarantine".equals(action))return context.getString(R.string.remove_on_device,to,from);
   if("mkdir".equals(action))return context.getString(R.string.create_folder_on_device,to,from);
   if("put".equals(action))return context.getString(R.string.copy_between_devices,from,to);
  }
  return context.getString(R.string.direction_unavailable);
 }

 String reason(Context context){
  switch(kind){
   case "excluded_child":return context.getString(R.string.issue_excluded_child);
   case "directory":return context.getString(R.string.issue_directory);
   case "conflict":return context.getString(R.string.issue_conflict);
   case "approval":return context.getString(R.string.issue_approval);
   case "oversized":return context.getString(R.string.issue_oversized);
   case "relay_oversized":return context.getString(R.string.issue_relay_oversized);
   case "permission":return context.getString(R.string.issue_permission);
   case "space":return context.getString(R.string.issue_space);
   case "changing":return context.getString(R.string.issue_changing);
   default:return context.getString(R.string.issue_recheck);
  }
 }

 String nextStep(Context context){
  if(paused)return context.getString(R.string.issue_resume);
  switch(kind){
   case "excluded_child":case "directory":
    return destination.isEmpty()?context.getString(R.string.issue_check_both)
     :context.getString(R.string.folder_check_destination,device(context,destination));
   case "conflict":return context.getString(R.string.issue_compare);
   case "approval":return context.getString(R.string.issue_review_removal);
   case "oversized":case "relay_oversized":
    if(!excluded&&"oversized".equals(kind))return context.getString(R.string.issue_check_capacity);
    return source.isEmpty()?context.getString(R.string.issue_check_source)
     :context.getString(R.string.copy_manually_between_devices,device(context,source),device(context,destination));
   case "permission":return context.getString(R.string.issue_check_access);
   case "space":return context.getString(R.string.issue_check_space);
   case "changing":return context.getString(R.string.issue_wait_for_change);
   default:return context.getString(R.string.issue_retry_automatic);
  }
 }
}
