package dev.syncslop.reporter;
import org.json.JSONObject;
import java.net.*;
import java.io.*;
import java.nio.charset.StandardCharsets;

final class Net {
 static String server(String value) throws Exception {
  URI uri = new URI(value);
  String host = uri.getHost();
  boolean overlay = host != null && host.matches("100\\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\\.[0-9]{1,3}\\.[0-9]{1,3}");
  if (host == null || uri.getUserInfo() != null || uri.getQuery() != null || uri.getFragment() != null ||
      !("https".equals(uri.getScheme()) || "http".equals(uri.getScheme()) && overlay))
   throw new IOException("Use your private dashboard address.");
  return value.replaceAll("/+$", "");
 }
 static JSONObject post(String server, String route, JSONObject value, String token) throws Exception {
  HttpURLConnection connection = (HttpURLConnection)new URL(server(server)+route).openConnection();
  connection.setConnectTimeout(10000); connection.setReadTimeout(10000);
  connection.setInstanceFollowRedirects(false); connection.setRequestMethod("POST");
  connection.setRequestProperty("Content-Type", "application/json");
  if(token != null) connection.setRequestProperty("Authorization", "Bearer "+token);
  connection.setDoOutput(true);
  try {
   try(OutputStream output=connection.getOutputStream()){output.write(value.toString().getBytes(StandardCharsets.UTF_8));}
   int code=connection.getResponseCode();
   InputStream input=code==200?connection.getInputStream():connection.getErrorStream();
   if(input==null) throw new IOException("Server returned "+code);
   ByteArrayOutputStream bytes=new ByteArrayOutputStream();
   try(InputStream read=input){byte[] chunk=new byte[2048]; int size; while((size=read.read(chunk))!=-1){bytes.write(chunk,0,size); if(bytes.size()>65536)throw new IOException("Server response too large");}}
   JSONObject result=new JSONObject(bytes.toString("UTF-8"));
   if(code!=200)throw new IOException(result.optString("error","Could not connect"));
   return result;
  }finally{connection.disconnect();}
 }
}
