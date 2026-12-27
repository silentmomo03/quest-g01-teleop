package local.questg1.check;

import android.app.Activity;
import android.app.Application;
import android.app.Instrumentation;
import android.content.Intent;
import android.os.Bundle;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** Test APK only: exercise the launcher's real button while the headset is unworn. */
public final class ConnectionInstrumentation extends Instrumentation {
    private volatile Activity launcher;
    private final CountDownLatch created = new CountDownLatch(1);
    private void texts(View view, List<String> result) {
        if (view instanceof TextView) result.add(((TextView)view).getText().toString());
        if (view instanceof ViewGroup) for (int i=0;i<((ViewGroup)view).getChildCount();i++) texts(((ViewGroup)view).getChildAt(i),result);
    }
    private Button connect(View view) {
        if (view instanceof Button && ((Button)view).getText().toString().equals("连接 G01")) return (Button)view;
        if (view instanceof ViewGroup) for (int i=0;i<((ViewGroup)view).getChildCount();i++) {
            Button found=connect(((ViewGroup)view).getChildAt(i));if(found!=null)return found;
        }
        return null;
    }
    @Override public void onCreate(Bundle args) { super.onCreate(args);start(); }
    @Override public void onStart() {
        Bundle result=new Bundle();long started=System.nanoTime();
        Application app=(Application)getTargetContext().getApplicationContext();
        Application.ActivityLifecycleCallbacks callback=new Application.ActivityLifecycleCallbacks() {
            public void onActivityCreated(Activity a,Bundle state) {
                if(a.getClass().getName().equals("local.questg1.launcher.MainActivity")){launcher=a;created.countDown();}
            }
            public void onActivityStarted(Activity a){} public void onActivityResumed(Activity a){}
            public void onActivityPaused(Activity a){} public void onActivityStopped(Activity a){}
            public void onActivitySaveInstanceState(Activity a,Bundle b){} public void onActivityDestroyed(Activity a){}
        };
        try {
            app.registerActivityLifecycleCallbacks(callback);
            Intent intent=new Intent(Intent.ACTION_MAIN).setClassName("local.questg1.observe","local.questg1.launcher.MainActivity")
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK|Intent.FLAG_ACTIVITY_CLEAR_TASK);
            getTargetContext().startActivity(intent);
            if(!created.await(10,TimeUnit.SECONDS))throw new Exception("launcher activity was not created");
            final boolean[] clicked={false};
            runOnMainSync(()->{Button b=connect(launcher.getWindow().getDecorView());if(b!=null&&b.isEnabled())clicked[0]=b.performClick();});
            if(!clicked[0])throw new Exception("connect button unavailable");
            while(System.nanoTime()-started<45_000_000_000L) {
                List<String> labels=new ArrayList<>();runOnMainSync(()->texts(launcher.getWindow().getDecorView(),labels));
                if(labels.contains("G01 已就绪")&&labels.contains("打开工作台")) {
                    result.putBoolean("connection_ready",true);result.putLong("elapsed_ms",(System.nanoTime()-started)/1_000_000L);
                    Thread.sleep(1000);finish(Activity.RESULT_OK,result);return;
                }
                if(labels.contains("连接未完成"))throw new Exception("launcher reported connection failure: "+labels.toString());
                Thread.sleep(250);
            }
            throw new Exception("launcher readiness timed out");
        } catch(Exception failure) {
            result.putString("error",failure.toString());finish(Activity.RESULT_CANCELED,result);
        } finally { app.unregisterActivityLifecycleCallbacks(callback); }
    }
}
