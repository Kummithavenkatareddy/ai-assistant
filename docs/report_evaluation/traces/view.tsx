import React from "react"
import {createRoot} from "react-dom/client"
import {ApprovalCard} from "./src/components/approvals/ApprovalCard"
import {useTaskActivity} from "./src/hooks/useTaskActivity"
import {webSocketService} from "./src/services/websocketService"
const listeners=new Set()
webSocketService.subscribeMessages=cb=>{listeners.add(cb);return ()=>listeners.delete(cb)}
window.fetch=async()=>new Promise(()=>{})
function View(){
 const [online,setOnline]=React.useState(false)
 const [approvals,setApprovals]=React.useState([])
 const {tasks,synchronized}=useTaskActivity(online)
 React.useEffect(()=>{
 window.connect=setOnline
 window.receive=msg=>{for(let f of listeners)f(msg);setApprovals(msg.pending_approvals)}
 },[])
 return <main><h1>SAM · Reconnection fixture</h1>
 {online && synchronized ? tasks.map(t=><section key={t.task_id} data-task={t.task_id}><h2>{t.goal}</h2><p>{t.status}</p>{approvals.filter(a=>a.parent_task_id===t.task_id).map(a=><article key={a.approval_id} data-id={a.approval_id}><ApprovalCard approval={a} onResolve={()=>{}}/></article>)}</section>):"Synchronizing"}</main>
}
createRoot(document.getElementById("root")).render(<View/>)
