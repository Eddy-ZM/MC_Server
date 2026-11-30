package dev.ziwenmu.worldselector;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.JsonToken;
import java.io.StringReader;
import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** Raw UTF-8 JSON framing shared with the client selector components. */
final class PrejoinProtocol {
    static final String CHANNEL = "mcws:select";
    static final int MAX_PAYLOAD = 16 * 1024;
    static final int PAGE_SIZE = 16;
    static final int MAX_WORLDS = 256;
    private static final Gson JSON = new GsonBuilder().disableHtmlEscaping().create();
    record World(String id, String name, boolean available) { }

    static String name(String value) {
        if (value == null) throw new IllegalArgumentException();
        StringBuilder result = new StringBuilder();
        for(int offset=0;offset<value.length();){
            int point=value.codePointAt(offset);offset+=Character.charCount(point);
            if(point<32 || point==127)continue;
            if(result.length()+Character.charCount(point)>160)break;
            result.appendCodePoint(point);
        }
        return result.toString();
    }

    static boolean worldId(String value) { return value != null && value.matches("[1-9][0-9]{0,8}"); }

    static JsonObject envelope(String type, String nonce) {
        if (nonce == null || !nonce.matches("[a-f0-9]{32}")) throw new IllegalArgumentException();
        JsonObject result = new JsonObject();
        result.addProperty("v", 1); result.addProperty("type", type); result.addProperty("nonce", nonce);
        return result;
    }

    static byte[] encode(JsonObject message) {
        byte[] raw = JSON.toJson(message).getBytes(StandardCharsets.UTF_8);
        if (raw.length > MAX_PAYLOAD) throw new IllegalArgumentException("Selector payload is too large");
        return raw;
    }

    static List<JsonObject> catalog(String nonce, List<World> worlds) {
        if (worlds.size() > MAX_WORLDS) throw new IllegalArgumentException();
        Set<String> identifiers = new HashSet<>();
        for (World world : worlds) {
            if (!worldId(world.id()) || !identifiers.add(world.id())) throw new IllegalArgumentException();
        }
        int pages = Math.max(1, (worlds.size() + PAGE_SIZE - 1) / PAGE_SIZE);
        List<JsonObject> result = new ArrayList<>();
        for (int page = 0; page < pages; page++) {
            JsonObject message = envelope("catalog", nonce);
            message.addProperty("page", page); message.addProperty("pages", pages);
            JsonArray entries = new JsonArray();
            for (int index = page * PAGE_SIZE; index < Math.min(worlds.size(), (page + 1) * PAGE_SIZE); index++) {
                World world = worlds.get(index); JsonObject entry = new JsonObject();
                entry.addProperty("id", world.id()); entry.addProperty("name", name(world.name()));
                entry.addProperty("available", world.available()); entries.add(entry);
            }
            message.add("worlds", entries); encode(message); result.add(message);
        }
        return List.copyOf(result);
    }

    static JsonObject waitMessage(String nonce, String message, int sequence) {
        if (sequence < 1) throw new IllegalArgumentException();
        JsonObject result = envelope("wait", nonce);
        result.addProperty("message", name(message)); result.addProperty("sequence", sequence);
        return result;
    }

    static JsonObject reply(byte[] raw, String nonce) {
        if (raw == null || raw.length == 0 || raw.length > MAX_PAYLOAD) throw new IllegalArgumentException();
        try {
            String text = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(raw)).toString();
            JsonObject result = new JsonObject(); Set<String> seen = new HashSet<>();
            try (JsonReader reader = new JsonReader(new StringReader(text))) {
                reader.setLenient(false); reader.beginObject();
                while (reader.hasNext()) {
                    String key = reader.nextName();
                    if (!seen.add(key) || seen.size() > 5) throw new IllegalArgumentException();
                    if (key.equals("v") || key.equals("sequence")) {
                        if (reader.peek() != JsonToken.NUMBER) throw new IllegalArgumentException();
                        String value = reader.nextString();
                        if (!value.matches("0|[1-9][0-9]{0,8}")) throw new IllegalArgumentException();
                        result.addProperty(key, Integer.parseInt(value));
                    } else {
                        if (reader.peek() != JsonToken.STRING) throw new IllegalArgumentException();
                        String value = reader.nextString();
                        if (value.length() > 160) throw new IllegalArgumentException();
                        result.addProperty(key, value);
                    }
                }
                reader.endObject();
                if (reader.peek() != JsonToken.END_DOCUMENT) throw new IllegalArgumentException();
            }
            if (!result.has("v") || result.get("v").getAsInt() != 1 || !result.has("type") ||
                    !result.has("nonce") || !nonce.equals(result.get("nonce").getAsString())) throw new IllegalArgumentException();
            String type = result.get("type").getAsString();
            Set<String> expected = new HashSet<>(Set.of("v", "type", "nonce"));
            if (type.equals("select")) {
                expected.add("world_id");
                if (!result.has("world_id") || !worldId(result.get("world_id").getAsString())) throw new IllegalArgumentException();
            } else if (type.equals("ack")) {
                if (result.has("sequence")) expected.add("sequence");
            } else if (!type.equals("cancel")) throw new IllegalArgumentException();
            if (!seen.equals(expected)) throw new IllegalArgumentException();
            return result;
        } catch (Exception malformed) {
            throw new IllegalArgumentException("Invalid selector response");
        }
    }
}
