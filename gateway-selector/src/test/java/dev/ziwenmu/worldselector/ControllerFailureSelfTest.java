package dev.ziwenmu.worldselector;

import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;

/** Stable machine-code mapping without reflecting a controller's untrusted text. */
public final class ControllerFailureSelfTest {
    private static int checks;
    private static final String PRIVATE = "C:\\private\\server.properties password=do-not-echo";
    private static final String FALLBACK = "存档控制服务暂时不可用，请稍后重连或联系管理员。";

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
        checks++;
    }

    private static JsonObject payload(String code) {
        JsonObject value = new JsonObject();
        value.addProperty("code", code);
        value.addProperty("error", PRIVATE);
        value.addProperty("message", PRIVATE);
        value.addProperty("userMessage", PRIVATE);
        return value;
    }

    private static void accepted(String action, int status, String code, String expected) {
        ControllerFailure failure = ControllerFailure.fromHttp(action, status, payload(code));
        require(code.equals(failure.code()), "allowed machine code must be retained");
        require(expected.equals(failure.userMessage()) && expected.equals(failure.getMessage()), "fixed safe message must be used");
        require(!failure.toString().contains(PRIVATE) && !failure.getMessage().contains("do-not-echo"), "private controller text must never escape");
    }

    private static void rejected(String action, int status, JsonObject body) {
        ControllerFailure failure = ControllerFailure.fromHttp(action, status, body);
        require("controller_unavailable".equals(failure.code()), "unrecognized action/status/code must be generic");
        require(FALLBACK.equals(failure.userMessage()) && FALLBACK.equals(failure.getMessage()), "generic failure must be fixed and safe");
        require(!failure.toString().contains(PRIVATE), "private server errors must not be reflected");
    }

    public static void main(String[] args) {
        accepted("ensure", 503, "insufficient_memory", "主机可用内存不足，所选存档暂未启动。请联系管理员。");
        accepted("ensure", 503, "backend_port_busy", "所选存档的后台端口已被占用，存档暂未启动。请联系管理员。");
        accepted("ensure", 503, "backend_start_failed", "所选存档暂时无法启动，请联系管理员检查启动日志。");
        for (String action : Set.of("catalog", "ensure", "authorize")) {
            accepted(action, 403, "not_whitelisted", "该账号未在存档白名单中，无法进入。请联系管理员。");
            accepted(action, 403, "gateway_stopping", "存档入口正在停止，暂时无法进入。请稍后重连。");
        }
        for (String action : Set.of("ensure", "authorize")) {
            accepted(action, 404, "world_not_found", "所选存档不存在或已被删除，请重新连接后选择存档。");
        }
        for (String code : Set.of("insufficient_memory", "backend_port_busy", "backend_start_failed", "not_whitelisted", "world_not_found", "gateway_stopping")) {
            for (int status : new int[]{0, 200, 202, 400, 401, 409, 500}) rejected("ensure", status, payload(code));
            rejected("heartbeat", 503, payload(code));
            rejected("admin-delete", 403, payload(code));
            rejected(null, 503, payload(code));
        }
        rejected("catalog", 503, payload("insufficient_memory"));
        rejected("authorize", 503, payload("backend_start_failed"));
        rejected("ensure", 503, payload("gateway_stopping"));
        rejected("catalog", 404, payload("world_not_found"));
        rejected("ensure", 503, payload("INSUFFICIENT_MEMORY"));
        rejected("ensure", 503, payload(" insufficient_memory"));
        rejected("ensure", 503, payload(PRIVATE));
        rejected("ensure", 503, null);
        rejected("ensure", 503, new JsonObject());
        JsonObject invalid = new JsonObject();
        invalid.add("code", JsonNull.INSTANCE); rejected("ensure", 503, invalid);
        invalid.addProperty("code", true); rejected("ensure", 503, invalid);
        invalid.addProperty("code", 503); rejected("ensure", 503, invalid);
        invalid.add("code", new JsonArray()); rejected("ensure", 503, invalid);
        invalid.add("code", new JsonObject()); rejected("ensure", 503, invalid);
        ControllerFailure failure = ControllerFailure.fromHttp("ensure", 503, payload("insufficient_memory"));
        try {
            CompletableFuture.failedFuture(failure).thenApply(value -> null).join();
            throw new AssertionError("typed controller failure must remain exceptional");
        } catch (CompletionException wrapped) {
            require(wrapped.getCause() == failure, "async chains preserve the typed safe failure for the owner to unwrap");
        }
        System.out.println("ControllerFailureSelfTest: " + checks + " checks passed");
    }
}
