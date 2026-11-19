import * as THREE from "three";
import {GLTFLoader} from "three/addons/loaders/GLTFLoader.js";
import {VRMLoaderPlugin, VRMUtils} from "/node_modules/@pixiv/three-vrm/lib/three-vrm.module.js";

async function load() {
  const bytes = await (await fetch("/avatar.vrm")).arrayBuffer();
  const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256",bytes))]
    .map(x=>x.toString(16).padStart(2,"0")).join("");
  const gltf = await new GLTFLoader().register(p=>new VRMLoaderPlugin(p)).parseAsync(bytes, "");
  const vrm = gltf.userData.vrm;
  VRMUtils.rotateVRM0(vrm);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xc3c1c8);
  const sun = new THREE.DirectionalLight(0xfffbf8,1.32);
  sun.position.set(-.7,2.2,2.5);
  scene.add(sun,new THREE.AmbientLight(0xfffcff,1.47),vrm.scene);
  const renderer = new THREE.WebGLRenderer({antialias:true,preserveDrawingBuffer:true});
  renderer.setPixelRatio(1);
  document.body.appendChild(renderer.domElement);
  const human = vrm.humanoid, em = vrm.expressionManager, look = vrm.lookAt;
  const observedWeights=new Map();
  for(const exp of em?.expressions||[])for(const binding of exp.binds){
    const apply=binding.applyWeight.bind(binding);
    binding.applyWeight=weight=>{observedWeights.set(exp.expressionName,weight);return apply(weight);};
  }
  const rest = human.getNormalizedPose();
  if (look) look.autoUpdate=false;
  const bone = name=>human.getNormalizedBoneNode(name);
  const raw = name=>human.getRawBoneNode(name);
  const eyeQuat = name=>raw(name)?.quaternion.toArray() ?? null;
  const spring = vrm.springBoneManager;
  vrm.springBoneManager = undefined;
  const rad = Math.PI/180;
  let camera, config;
  function prepare(options) {
    vrm.scene.updateMatrixWorld(true);
    const v = raw("head").getWorldPosition(new THREE.Vector3());
    const left = raw("leftEye"), right = raw("rightEye");
    if (left && right) v.copy(left.getWorldPosition(new THREE.Vector3())).lerp(right.getWorldPosition(new THREE.Vector3()),.5);
    const c={width:768,height:768,ortho_height:.30,angle_deg:0,center:v.toArray(),distance:1.5,...options};
    renderer.setSize(c.width,c.height);
    const aspect=c.width/c.height, half=c.ortho_height/2;
    camera=c.fov_deg ? new THREE.PerspectiveCamera(c.fov_deg,aspect,.01,30) :
      new THREE.OrthographicCamera(-half*aspect,half*aspect,half,-half,.01,30);
    const center=new THREE.Vector3(...c.center);
    camera.position.copy(center).add(new THREE.Vector3(Math.sin(c.angle_deg*rad),0,Math.cos(c.angle_deg*rad)).multiplyScalar(c.distance));
    camera.lookAt(center);camera.updateMatrixWorld();camera.updateProjectionMatrix();
    config={...c,matrix_world:camera.matrixWorld.toArray(),projection:camera.projectionMatrix.toArray()};
    return config;
  }
  const morphs=()=>{
    const value=[];
    vrm.scene.traverse(o=>{if(o.isMesh && o.morphTargetInfluences)value.push(...o.morphTargetInfluences);});
    return value;
  };
  let zero;
  function pose(p,dt,draw) {
    human.setNormalizedPose(rest);
    if (bone("head")) bone("head").rotateOnAxis(new THREE.Vector3(0,1,0),rad*(p.head_yaw||0));
    if (bone("head")) {bone("head").rotateX(rad*(p.head_pitch||0));bone("head").rotateZ(rad*(p.head_roll||0));}
    em?.resetValues();
    const actual={},missing=[];
    for(const [name,weight] of Object.entries(p.weights||{})) {
      const e=em?.getExpression(name);
      if(!e||e.binds.length===0)missing.push(name);
      if(e) {em.setValue(name,weight);actual[name]={input:weight,binary:e.isBinary,bindings:e.binds.length,
        override_blink:e.overrideBlink,override_mouth:e.overrideMouth,override_look_at:e.overrideLookAt};}
    }
    if(look){look.yaw=p.gaze_yaw||0;look.pitch=-(p.gaze_pitch||0);}
    else if(p.gaze_yaw||p.gaze_pitch)missing.push("lookAt");
    vrm.update(dt);
    for(const name of Object.keys(actual))actual[name].applied_binding_weight=observedWeights.get(name)??null;
    scene.updateMatrixWorld(true);
    if(!draw)return;
    renderer.render(scene,camera);
    const m=morphs(), q=[eyeQuat("leftEye"),eyeQuat("rightEye")];
    const headQ=eyeQuat("head");
    if(!zero)zero={m,q,headQ};
    const changed=m.filter((x,i)=>Math.abs(x-zero.m[i])>1e-6).length;
    const eyeChanged=q.some((x,i)=>x?.some((v,j)=>Math.abs(v-zero.q[i][j])>1e-6));
    return {png:renderer.domElement.toDataURL("image/png").split(",")[1],actual,missing,
      changed_morph_influences:changed,changed_eye_bones:eyeChanged,raw_eye_quaternions:q,
      raw_head_quaternion:headQ,changed_head_bone:headQ.some((v,i)=>Math.abs(v-zero.headQ[i])>1e-6),
      calls:renderer.info.render.calls,triangles:renderer.info.render.triangles};
  }
  const textures=new Map();
  function pick(x,y,mirror=false){
    const ray=new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2((x+.5)/config.width*2-1,1-(y+.5)/config.height*2),camera);
    if(mirror){
      const head=bone("head");
      const reflect=p=>{head.worldToLocal(p);p.x=-p.x;return head.localToWorld(p);};
      const tip=reflect(ray.ray.origin.clone().add(ray.ray.direction));
      reflect(ray.ray.origin);ray.ray.direction.copy(tip).sub(ray.ray.origin).normalize();
    }
    const hits=ray.intersectObject(vrm.scene,true), result=[];
    for(const h of hits){
      const o=h.object, mat=Array.isArray(o.material)?o.material[h.face.materialIndex]:o.material;
      if(!mat?.visible||mat.isOutline||!o.visible||!h.face)continue;
      const t=mat.map, texUV=t?.channel===1?h.uv1:h.uv, uv=texUV?.clone();
      let alpha=null,size=null;
      if(t && uv && t.image){
        t.updateMatrix();t.transformUv(uv);
        if(!textures.has(t)){
          const canvas=document.createElement("canvas");canvas.width=t.image.width;canvas.height=t.image.height;
          const ctx=canvas.getContext("2d",{willReadFrequently:true});
          ctx.drawImage(t.image,0,0);textures.set(t,ctx);
        }
        const ctx=textures.get(t);size=[ctx.canvas.width,ctx.canvas.height];
        const pix=(v,n)=>Math.min(n-1,Math.max(0,Math.floor(v*n)));
        alpha=ctx.getImageData(pix(uv.x,size[0]),pix(uv.y,size[1]),1,1).data[3]/255*mat.opacity;
      }
      result.push({mesh:o.name,material:mat.name,triangle:h.faceIndex,vertices:[h.face.a,h.face.b,h.face.c],depth:h.distance,point:h.point.toArray(),
        uv_set:t?.channel??0,mesh_uv:texUV?.toArray(),texture_uv:uv?.toArray(),texture_size:size,alpha,
        alpha_test:mat.alphaTest,texture_origin:"top_left",native_layer_mapping:"unverified"});
    }
    return result;
  }
  window.avatar={digest,prepare,pose,pick,restore:()=>{const r=pose({},0,true);vrm.springBoneManager=spring;
    return {zero_morph_differences:r.changed_morph_influences,eye_bones_at_baseline:!r.changed_eye_bones,
      head_at_baseline:!r.changed_head_bone,camera_matrix_at_baseline:config.matrix_world.every((v,i)=>v===camera.matrixWorld.elements[i]),
      physics_restored:vrm.springBoneManager===spring};}};
}
load().catch(e=>window.problem=String(e));

