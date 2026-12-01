package dev.ziwenmu.worldselector;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import java.util.Set;

/** Safe controller failures: only owner-defined codes, statuses and actions survive. */
public final class ControllerFailure extends RuntimeException {
    private static final String UNAVAILABLE = "存档控制服务暂时不可用，请稍后重连或联系管理员。";
    private static final Set<String> ACCESS_ACTIONS = Set.of("catalog", "ensure", "authorize");
    private static final Set<String> WORLD_ACTIONS = Set.of("ensure", "authorize");
    private final String code;
    private final String userMessage;

    private ControllerFailure(String code, String message) {
        super(message);
        this.code = code;
        this.userMessage = message;
    }

    public String code() { return code; }
    public String userMessage() { return userMessage; }

    /** Ignore free-text server errors, private paths, unknown codes and wrong statuses. */
    public static ControllerFailure fromHttp(String action, int status, JsonObject payload) {
        JsonElement element = payload == null ? null : payload.get("code");
        String code = element != null && element.isJsonPrimitive() && element.getAsJsonPrimitive().isString()
                ? element.getAsString() : "";
        if ("ensure".equals(action) && status == 503) {
            switch (code) {
                case "insufficient_memory":
                    return new ControllerFailure(code, "主机可用内存不足，所选存档暂未启动。请联系管理员。");
                case "backend_port_busy":
                    return new ControllerFailure(code, "所选存档的后台端口已被占用，存档暂未启动。请联系管理员。");
                case "backend_start_failed":
                    return new ControllerFailure(code, "所选存档暂时无法启动，请联系管理员检查启动日志。");
                default:
                    break;
            }
        }
        if (action != null && ACCESS_ACTIONS.contains(action) && status == 403) {
            if ("not_whitelisted".equals(code)) {
                return new ControllerFailure(code, "该账号未在存档白名单中，无法进入。请联系管理员。");
            }
            if ("gateway_stopping".equals(code)) {
                return new ControllerFailure(code, "存档入口正在停止，暂时无法进入。请稍后重连。");
            }
        }
        if (action != null && WORLD_ACTIONS.contains(action) && status == 404 && "world_not_found".equals(code)) {
            return new ControllerFailure(code, "所选存档不存在或已被删除，请重新连接后选择存档。");
        }
        return new ControllerFailure("controller_unavailable", UNAVAILABLE);
    }
}
