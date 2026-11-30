package dev.ziwen.mcws.client;

import java.util.List;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.Connection;
import net.minecraft.network.chat.Component;

final class SelectorScreen extends Screen {
    private final Screen parent;private final ProtocolState state;private final Connection connection;
    private int page,seen=-1,rows;private String candidate;
    SelectorScreen(Screen parent,ProtocolState state,Connection connection){super(Component.literal("选择存档"));this.parent=parent;this.state=state;this.connection=connection;}
    private int pages(){return Math.max(1,(state.worlds().size()+rows-1)/rows);}
    protected void init(){
        rows=Math.max(1,Math.min(10,(height-150)/24));page=Math.max(0,Math.min(page,pages()-1));seen=state.revision();
        int w=Math.min(520,width-40),left=(width-w)/2;List<ProtocolState.World> worlds=state.worlds();
        for(int i=0;i<rows;i++){int index=page*rows+i;if(index>=worlds.size())break;ProtocolState.World world=worlds.get(index);
            String label=(world.id.equals(candidate)?"▶ ":"")+"存档 #"+world.id+" · "+world.name+(world.available?"":"（不可用）");
            Button row=Button.builder(Component.literal(font.plainSubstrByWidth(label,w-12)),button->{candidate=world.id;refresh();}).bounds(left,55+i*24,w,20).build();row.active=world.available&&!state.chosen();addRenderableWidget(row);
        }
        int y=height-70;Button previous=Button.builder(Component.literal("上一页"),b->{page--;refresh();}).bounds(left,y,75,20).build();previous.active=page>0&&!state.chosen();addRenderableWidget(previous);
        Button next=Button.builder(Component.literal("下一页"),b->{page++;refresh();}).bounds(left+w-75,y,75,20).build();next.active=page+1<pages()&&!state.chosen();addRenderableWidget(next);
        Button enter=Button.builder(Component.literal(state.chosen()?"正在连接…":"进入存档"),b->state.choose(candidate)).bounds(left,height-42,(w-8)/2,20).build();enter.active=candidate!=null&&state.complete()&&!state.chosen();addRenderableWidget(enter);
        addRenderableWidget(Button.builder(Component.literal("取消"),b->state.cancel()).bounds(left+(w+8)/2,height-42,(w-8)/2,20).build());
    }
    private void refresh(){clearWidgets();init();}
    public void tick(){
        if(parent!=null)parent.tick();else if(connection.isConnected())connection.tick();else connection.handleDisconnection();
        if(seen!=state.revision())refresh();
    }
    public void render(GuiGraphics graphics,int mouseX,int mouseY,float partial){
        renderBackground(graphics);graphics.drawCenteredString(font,title,width/2,16,0xffffff);
        graphics.drawCenteredString(font,"正版身份已验证 · 选择后直接进入存档",width/2,34,0xb7c7ad);
        graphics.drawCenteredString(font,font.plainSubstrByWidth(state.status(),Math.max(40,width-30)),width/2,height-94,0xe0e0e0);
        graphics.drawCenteredString(font,(page+1)+" / "+pages(),width/2,height-64,0xb7c7ad);
        if(state.complete()&&state.worlds().isEmpty())graphics.drawCenteredString(font,"当前没有可进入的存档，请联系管理员。",width/2,65,0xff9999);
        super.render(graphics,mouseX,mouseY,partial);
    }
    public boolean mouseScrolled(double x,double y,double delta){if(!state.chosen()&&delta!=0){page=Math.max(0,Math.min(page+(delta<0?1:-1),pages()-1));refresh();return true;}return super.mouseScrolled(x,y,delta);}
    public void onClose(){state.cancel();}
    public boolean isPauseScreen(){return false;}
}
