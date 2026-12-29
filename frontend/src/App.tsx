import { usePath } from "./lib/router";
import Home from "./pages/Home";
import Panel from "./pages/Panel";

export default function App() {
  const path = usePath();
  return path.startsWith("/panel") ? <Panel /> : <Home />;
}
