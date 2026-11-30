package dev.mcws.client;

import net.minecraft.client.gui.GuiGraphicsExtractor;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.Connection;
import net.minecraft.network.chat.Component;
import java.util.List;

/** A login screen only: no ClientLevel, player or backend is created here. */
public final class SelectorScreen extends Screen {
    private final SelectorSession session;
    private final Screen connecting;
    private final Connection connection;
    private int offset;
    public SelectorScreen(SelectorSession session, Screen connecting, Connection connection) {
        super(Component.literal("选择服务器存档"));
        this.session=session; this.connecting=connecting; this.connection=connection;
    }
    public void refresh() { if (this.minecraft != null) this.rebuildWidgets(); }
    private int rows() { return Math.max(1,Math.min(16,(this.height-155)/24)); }
    private int left() { return Math.max(12,(this.width-Math.min(350,this.width-36))/2); }
    private int listWidth() { return Math.min(350,this.width-36); }
    @Override protected void init() {
        int x=left(), w=listWidth(), bottom=this.height-51;
        if (!session.confirmed()) {
            List<SelectorSession.World> worlds=session.worlds();
            offset=Math.max(0,Math.min(offset,Math.max(0,worlds.size()-rows())));
            for (int index=0;index<rows() && index+offset<worlds.size();index++) {
                SelectorSession.World world=worlds.get(index+offset);
                String label=(world.id().equals(session.chosen())?"✓ ":"")+"#"+world.id()+" · "+world.name()+(world.available()?"":"（暂不可用）");
                Button row=Button.builder(Component.literal(label),button->session.choose(world.id())).bounds(x,72+index*24,w,20).build();
                row.active=world.available();this.addRenderableWidget(row);
            }
            Button previous=Button.builder(Component.literal("上一页"),button->{offset=0;session.page(session.page()-1);}).bounds(x,bottom-26,80,20).build();
            previous.active=session.hasPage(session.page()-1);this.addRenderableWidget(previous);
            Button next=Button.builder(Component.literal("下一页"),button->{offset=0;session.page(session.page()+1);}).bounds(x+w-80,bottom-26,80,20).build();
            next.active=session.hasPage(session.page()+1);this.addRenderableWidget(next);
            Button confirm=Button.builder(Component.literal("进入所选存档"),button->session.confirm()).bounds(x,bottom,w-88,20).build();
            confirm.active=session.canConfirm();this.addRenderableWidget(confirm);
        }
        this.addRenderableWidget(Button.builder(Component.literal("取消连接"),button->session.cancel()).bounds(x+w-80,bottom,80,20).build());
    }
    @Override public boolean mouseScrolled(double x,double y,double horizontal,double vertical) {
        if (!session.confirmed() && vertical!=0) {
            int next=Math.max(0,Math.min(Math.max(0,session.worlds().size()-rows()),offset+(vertical>0?-1:1)));
            if (next!=offset) {offset=next;refresh();return true;}
        }
        return super.mouseScrolled(x,y,horizontal,vertical);
    }
    @Override public void extractRenderState(GuiGraphicsExtractor graphics,int mouseX,int mouseY,float tick) {
        graphics.fill(0,0,this.width,this.height,0xff192216);
        graphics.fill(left()-5,65,left()+listWidth()+5,this.height-83,0xff293924);
        graphics.centeredText(this.font,this.title,this.width/2,18,0xffffffff);
        graphics.textWithWordWrap(this.font,Component.literal(session.status()),left(),38,listWidth(),0xffdddddd);
        if (!session.confirmed() && session.pages()>0)
            graphics.centeredText(this.font,Component.literal((session.page()+1)+" / "+session.pages()+"  · 滚轮可滚动列表"),this.width/2,this.height-72,0xffdddddd);
        super.extractRenderState(graphics,mouseX,mouseY,tick);
    }
    @Override public void tick() {
        if (connecting instanceof net.minecraft.client.gui.screens.ConnectScreen) connecting.tick();
        else if (connection.isConnected()) connection.tick();
        else connection.handleDisconnection();
    }
    @Override public boolean isPauseScreen() { return false; }
    @Override public void onClose() { session.cancel(); }
    @Override public boolean shouldCloseOnEsc() { return true; }
}
