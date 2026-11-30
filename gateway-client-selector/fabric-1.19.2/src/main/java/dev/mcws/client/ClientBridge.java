package dev.mcws.client;

import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.Connection;
import net.minecraft.network.chat.Component;
import java.util.function.Consumer;

public final class ClientBridge {
    private static Connection active;
    private static SelectorSession session;
    private static SelectorScreen screen;
    private ClientBridge() {}
    public static void receive(Connection connection,byte[] payload,Consumer<byte[]> reply) {
        Minecraft client=Minecraft.getInstance();
        client.execute(()->{
            if (!connection.isConnected()) return;
            if (client.level!=null) {connection.disconnect(Component.literal("存档选择只能在进入世界前执行。"));return;}
            if (active!=connection || session==null || session.closed()) {
                Screen previous=client.screen instanceof SelectorScreen?null:client.screen;
                if (session!=null && !session.closed()) session.cancel();
                active=connection;
                session=new SelectorSession(new SelectorSession.Ui() {
                    public void changed(boolean layout) {
                        if (client.screen!=screen) client.setScreen(screen);
                        else if (layout) screen.refresh();
                    }
                    public void ready() { if (client.screen==screen && previous!=null) client.setScreen(previous); }
                    public void disconnect(String reason) {
                        connection.disconnect(Component.literal(reason));
                        if (client.screen==screen && previous!=null) client.setScreen(previous);
                    }
                });
                screen=new SelectorScreen(session,previous,connection);
            }
            session.receive(payload,reply);
        });
    }
}
